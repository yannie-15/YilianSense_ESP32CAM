#include "capture_session.h"

#include <HTTPClient.h>
#include <WiFiClient.h>
#include <cstring>

#include "app_config.h"
#include "device_identity.h"

namespace yilian {
namespace {
constexpr char kProtocol[] = "yiliansense/1";
constexpr uint8_t kMaxSendAttempts = 3;

void wipe(char* buffer, size_t size) {
  volatile char* cursor = buffer;
  while (size-- > 0) *cursor++ = 0;
}

void emit(JsonDocument& event) {
  event["protocol"] = kProtocol;
  serializeJson(event, Serial);
  Serial.println();
}

bool safeToken(const char* value) {
  const size_t length = strlen(value);
  if (length < 32 || length > 128) return false;
  for (size_t index = 0; index < length; ++index) {
    const char c = value[index];
    if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
          (c >= '0' && c <= '9') || c == '-' || c == '_')) return false;
  }
  return true;
}

bool receiverAddress(const char* raw, String& normalized) {
  // A literal IPv4 address avoids DNS surprises and makes local deployment
  // independent of hostname/mDNS configuration. No credentials or URL path.
  normalized = raw;
  if (normalized.endsWith("/")) normalized.remove(normalized.length() - 1);
  if (!normalized.startsWith("http://") || normalized.length() >= 80) return false;
  const String authority = normalized.substring(7);
  const int separator = authority.indexOf(':');
  if (separator < 1) return false;
  IPAddress address;
  if (!address.fromString(authority.substring(0, separator)) ||
      address[0] == 0 || address[0] == 127 || address[0] >= 224) return false;
  const String port = authority.substring(separator + 1);
  if (port.isEmpty() || port.length() > 5) return false;
  for (size_t index = 0; index < port.length(); ++index) {
    if (port[index] < '0' || port[index] > '9') return false;
  }
  return port.toInt() > 0 && port.toInt() <= 65535;
}
}  // namespace

void CaptureSession::begin() { ready(); }

void CaptureSession::ready() {
  StaticJsonDocument<256> event;
  event["event"] = "ready";
  event["firmware"] = YILIAN_FIRMWARE_VERSION;
  event["device_id"] = deviceId();
  event["camera_ready"] = camera_.initialized();
  emit(event);
}

void CaptureSession::error(const char* code, int http_status) {
  StaticJsonDocument<192> event;
  event["event"] = "error";
  event["code"] = code;
  if (http_status != 0) event["http_status"] = http_status;
  emit(event);
}

void CaptureSession::readSerial() {
  // Bound work per loop so malformed serial input cannot starve capture.
  for (size_t consumed = 0; consumed < 512 && Serial.available(); ++consumed) {
    const char c = static_cast<char>(Serial.read());
    if (c == '\r') continue;
    if (c == '\n') {
      if (discard_serial_line_) {
        error("serial_line_too_long");
      } else if (serial_length_ > 0) {
        serial_line_[serial_length_] = '\0';
        handleCommand(serial_line_);
      }
      wipe(serial_line_, sizeof(serial_line_));
      serial_length_ = 0;
      discard_serial_line_ = false;
    } else if (serial_length_ < sizeof(serial_line_) - 1 &&
               !discard_serial_line_ && c != '\0') {
      serial_line_[serial_length_++] = c;
    } else {
      discard_serial_line_ = true;
    }
  }
}

void CaptureSession::handleCommand(char* line) {
  // Parse in-place: secrets stay in serial_line_, which is wiped by caller.
  StaticJsonDocument<1536> request;
  if (deserializeJson(request, line) || !request["command"].is<const char*>()) {
    error("invalid_command");
    return;
  }
  const char* command = request["command"];
  if (strcmp(command, "hello") == 0) {
    ready();
  } else if (strcmp(command, "configure") == 0) {
    configure(request);
  } else if (strcmp(command, "start") == 0) {
    if (running_) {
      error("already_running");
    } else if (!configured_ || !reachable_ || !wifi_.staConnected()) {
      error("receiver_not_ready");
    } else if (!camera_.prepareSession()) {
      error("camera_startup_failed");
    } else {
      running_ = true;
      started_ms_ = millis();
      sequence_ = 1;
      succeeded_ = failed_ = 0;
      StaticJsonDocument<192> event;
      event["event"] = "started";
      event["planned"] = planned_;
      event["duration_seconds"] = duration_seconds_;
      event["interval_seconds"] = interval_seconds_;
      emit(event);
    }
  } else if (strcmp(command, "stop") == 0) {
    finishSession(true);
  } else {
    error("unknown_command");
  }
}

void CaptureSession::configure(JsonDocument& request) {
  if (running_) {
    error("already_running");
    return;
  }
  if (!request["ssid"].is<const char*>() ||
      !request["password"].is<const char*>() ||
      !request["receiver_url"].is<const char*>() ||
      !request["token"].is<const char*>() ||
      (request.containsKey("duration_seconds") &&
       !request["duration_seconds"].is<uint32_t>()) ||
      (request.containsKey("interval_seconds") &&
       !request["interval_seconds"].is<uint32_t>())) {
    error("invalid_configuration");
    return;
  }
  const char* ssid = request["ssid"];
  const char* password = request["password"];
  const char* token = request["token"];
  const uint32_t duration = request["duration_seconds"] | 3600U;
  const uint32_t interval = request["interval_seconds"] | 240U;
  String address;
  if (strlen(ssid) == 0 || strlen(ssid) > 32 || strlen(password) < 8 ||
      strlen(password) > 63 || !safeToken(token) ||
      !receiverAddress(request["receiver_url"], address) || interval < 2 ||
      duration < interval || duration > 86400U || duration / interval > 1000U) {
    error("invalid_configuration");
    return;
  }
  configured_ = false;
  reachable_ = false;
  connected_reported_ = false;
  wipe(token_, sizeof(token_));
  strlcpy(token_, token, sizeof(token_));
  strlcpy(receiver_url_, address.c_str(), sizeof(receiver_url_));
  duration_seconds_ = duration;
  interval_seconds_ = interval;
  planned_ = duration / interval;
  sequence_ = 1;
  succeeded_ = failed_ = 0;
  wifi_.configure(ssid, password);
  configured_ = true;
  probe_pending_ = true;
  StaticJsonDocument<192> event;
  event["event"] = "configured";
  event["planned"] = planned_;
  emit(event);
}

int CaptureSession::post(const char* path, uint8_t* body, size_t length,
                         const char* content_type, uint32_t sequence) {
  if (!wifi_.staConnected()) return -100;
  WiFiClient client;
  HTTPClient http;
  http.setConnectTimeout(3000);
  http.setTimeout(5000);
  http.setReuse(false);
  if (!http.begin(client, String(receiver_url_) + path)) return -101;
  http.addHeader("Content-Type", content_type);
  http.addHeader("X-Session-Token", token_);
  http.addHeader("X-Device-ID", deviceId());
  if (sequence > 0) http.addHeader("X-Capture-Sequence", String(sequence));
  const int status = http.POST(body, length);
  http.end();
  return status;
}

void CaptureSession::probeReceiver() {
  probe_pending_ = false;
  StaticJsonDocument<256> payload;
  payload["device_id"] = deviceId();
  payload["firmware"] = YILIAN_FIRMWARE_VERSION;
  payload["planned"] = planned_;
  payload["interval_seconds"] = interval_seconds_;
  payload["duration_seconds"] = duration_seconds_;
  String body;
  serializeJson(payload, body);
  const int status = post("/hello", reinterpret_cast<uint8_t*>(
                                      const_cast<char*>(body.c_str())),
                          body.length(), "application/json");
  if (status < 200 || status >= 300) {
    error("receiver_unreachable", status);
    return;
  }
  reachable_ = true;
  StaticJsonDocument<128> event;
  event["event"] = "reachable";
  emit(event);
}

void CaptureSession::captureDueFrame() {
  if (!wifi_.staConnected()) {
    finishFrame(false, -100, "wifi_disconnected");
    return;
  }
  const AcquiredFrame acquired = camera_.acquireFrame(YILIAN_CAPTURE_LOCK_TIMEOUT_MS);
  if (acquired.status != FrameAcquireStatus::kOk || acquired.frame == nullptr) {
    finishFrame(false, 0, "camera_capture_failed");
    return;
  }
  pending_frame_ = acquired.frame;
  send_attempts_ = 0;
  next_send_ms_ = millis();
}

void CaptureSession::sendPendingFrame() {
  ++send_attempts_;
  const int status = post("/capture", pending_frame_->buf, pending_frame_->len,
                          "image/jpeg", sequence_);
  if (status >= 200 && status < 300) {
    finishFrame(true, status, "");
  } else if (send_attempts_ >= kMaxSendAttempts ||
             (status >= 400 && status < 500 && status != 408 && status != 429)) {
    finishFrame(false, status, "upload_failed");
  } else {
    // Keep exactly the same JPEG and sequence after a lost acknowledgement.
    next_send_ms_ = millis() + 1000;
  }
}

void CaptureSession::finishFrame(bool success, int http_status, const char* code) {
  const size_t bytes = pending_frame_ == nullptr ? 0 : pending_frame_->len;
  if (pending_frame_ != nullptr) {
    camera_.releaseFrame(pending_frame_);
    pending_frame_ = nullptr;
  }
  if (success) ++succeeded_;
  else ++failed_;
  StaticJsonDocument<256> event;
  event["event"] = success ? "captured" : "failed";
  event["sequence"] = sequence_;
  event["index"] = sequence_;
  event["http_status"] = http_status;
  event["bytes"] = bytes;
  if (!success) event["code"] = code;
  emit(event);
  ++sequence_;
}

void CaptureSession::finishSession(bool stopped) {
  StaticJsonDocument<192> event;
  event["event"] = stopped ? "stopped" : "complete";
  event["planned"] = planned_;
  event["succeeded"] = succeeded_;
  event["failed"] = failed_;
  emit(event);
  reset();
}

void CaptureSession::reset() {
  if (pending_frame_ != nullptr) {
    camera_.releaseFrame(pending_frame_);
    pending_frame_ = nullptr;
  }
  running_ = configured_ = probe_pending_ = reachable_ = false;
  connected_reported_ = false;
  wipe(token_, sizeof(token_));
  wipe(receiver_url_, sizeof(receiver_url_));
  wifi_.clear();
}

void CaptureSession::service() {
  readSerial();
  if (!configured_) return;
  if (wifi_.staConnected() && !connected_reported_) {
    connected_reported_ = true;
    StaticJsonDocument<192> event;
    event["event"] = "connected";
    event["ip"] = wifi_.activeIp().toString();
    emit(event);
  } else if (!wifi_.staConnected()) {
    connected_reported_ = false;
  }
  if (wifi_.staConnected() && probe_pending_) probeReceiver();
  if (!running_) return;
  if (pending_frame_ != nullptr) {
    if (static_cast<int32_t>(millis() - next_send_ms_) >= 0) sendPendingFrame();
    return;
  }
  const uint32_t elapsed_ms = millis() - started_ms_;
  if (sequence_ <= planned_ &&
      elapsed_ms >= sequence_ * interval_seconds_ * 1000UL) {
    captureDueFrame();
  } else if (sequence_ > planned_ && elapsed_ms >= duration_seconds_ * 1000UL) {
    finishSession(false);
  }
}
}  // namespace yilian
