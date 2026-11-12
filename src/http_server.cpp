#include "http_server.h"

#include <ArduinoJson.h>
#include <ESP.h>
#include <esp_timer.h>
#include <cstring>

#include "app_config.h"
#include "device_identity.h"
#include "log.h"
#include "runtime_metrics.h"

namespace yilian {
namespace {
constexpr char kTag[] = "http";
constexpr char kStreamContentType[] =
    "multipart/x-mixed-replace;boundary=frame";

void setCommonHeaders(httpd_req_t* req) {
  httpd_resp_set_hdr(req, "Cache-Control", "no-store");
  httpd_resp_set_hdr(req, "X-Content-Type-Options", "nosniff");
}

bool isAllowedConfigKey(const char* key) {
  return strcmp(key, "frame_size") == 0 ||
         strcmp(key, "jpeg_quality") == 0 ||
         strcmp(key, "brightness") == 0 || strcmp(key, "contrast") == 0 ||
         strcmp(key, "horizontal_mirror") == 0 ||
         strcmp(key, "vertical_flip") == 0;
}

bool isAllowedLightKey(const char* key) {
  return strcmp(key, "enabled") == 0 || strcmp(key, "brightness") == 0;
}

bool constantTimeEquals(const char* left, const char* right, size_t length) {
  uint8_t difference = 0;
  for (size_t index = 0; index < length; ++index) {
    difference |= static_cast<uint8_t>(left[index] ^ right[index]);
  }
  return difference == 0;
}

String requestHostWithoutPort(httpd_req_t* req, const String& fallback) {
  const size_t header_length = httpd_req_get_hdr_value_len(req, "Host");
  if (header_length == 0 || header_length >= 64) {
    return fallback;
  }
  char host_header[64];
  if (httpd_req_get_hdr_value_str(req, "Host", host_header,
                                  sizeof(host_header)) != ESP_OK) {
    return fallback;
  }

  String host;
  for (size_t index = 0; host_header[index] != '\0'; ++index) {
    const char character = host_header[index];
    if (character == ':') {
      break;
    }
    const bool allowed = isalnum(static_cast<unsigned char>(character)) ||
                         character == '.' || character == '-';
    if (!allowed) {
      return fallback;
    }
    host += character;
  }
  return host.length() > 0 ? host : fallback;
}
}  // namespace

bool HttpServer::begin() {
  if (stream_slot_ == nullptr) {
    stream_slot_ = xSemaphoreCreateMutex();
  }
  if (stream_slot_ == nullptr) {
    YILIAN_LOGE(kTag, "无法创建流连接互斥量");
    return false;
  }

  httpd_config_t control_config = HTTPD_DEFAULT_CONFIG();
  control_config.server_port = YILIAN_HTTP_PORT;
  control_config.max_uri_handlers = 12;
  control_config.max_open_sockets = 5;
  control_config.lru_purge_enable = true;
  control_config.stack_size = 8192;
  control_config.recv_wait_timeout = 5;
  control_config.send_wait_timeout = 5;
  esp_err_t result = httpd_start(&control_server_, &control_config);
  if (result != ESP_OK) {
    YILIAN_LOGE(kTag, "控制 HTTP 服务启动失败: 0x%04X",
                static_cast<unsigned>(result));
    control_server_ = nullptr;
    return false;
  }

  bool routes_ok = true;
  routes_ok &= registerHandler(control_server_, "/", HTTP_GET, handleIndex);
  routes_ok &=
      registerHandler(control_server_, "/capture", HTTP_GET, handleCapture);
  routes_ok &= registerHandler(control_server_, "/stream", HTTP_GET,
                               handleStreamRedirect);
  routes_ok &=
      registerHandler(control_server_, "/health", HTTP_GET, handleHealth);
  routes_ok &= registerHandler(control_server_, "/config", HTTP_GET,
                               handleGetConfig);
  routes_ok &= registerHandler(control_server_, "/config", HTTP_POST,
                               handlePostConfig);
  routes_ok &=
      registerHandler(control_server_, "/light", HTTP_GET, handleGetLight);
  routes_ok &=
      registerHandler(control_server_, "/light", HTTP_POST, handlePostLight);
  httpd_register_err_handler(control_server_, HTTPD_404_NOT_FOUND,
                             handleNotFound);
  if (!routes_ok) {
    YILIAN_LOGE(kTag, "控制接口注册不完整，停止 HTTP 服务");
    stop();
    return false;
  }

  httpd_config_t stream_config = HTTPD_DEFAULT_CONFIG();
  stream_config.server_port = YILIAN_STREAM_PORT;
  // 每个 HTTPD 实例需要不同的 UDP 控制端口。
  stream_config.ctrl_port = control_config.ctrl_port + 1;
  stream_config.max_uri_handlers = 2;
  // 收紧流服务的连接资源；业务层 stream_slot_ 仍只允许一个活动流处理器。
  stream_config.max_open_sockets = 4;
  stream_config.lru_purge_enable = true;
  stream_config.stack_size = 8192;
  stream_config.recv_wait_timeout = 5;
  stream_config.send_wait_timeout = 5;
  result = httpd_start(&stream_server_, &stream_config);
  if (result != ESP_OK) {
    YILIAN_LOGE(kTag, "MJPEG HTTP 服务启动失败: 0x%04X",
                static_cast<unsigned>(result));
    stream_server_ = nullptr;
    return false;
  }
  if (!registerHandler(stream_server_, "/stream", HTTP_GET, handleStream)) {
    httpd_stop(stream_server_);
    stream_server_ = nullptr;
    return false;
  }
  httpd_register_err_handler(stream_server_, HTTPD_404_NOT_FOUND,
                             handleNotFound);

  YILIAN_LOGI(kTag, "控制接口端口=%u，MJPEG 端口=%u（最多 1 个流客户端）",
              static_cast<unsigned>(YILIAN_HTTP_PORT),
              static_cast<unsigned>(YILIAN_STREAM_PORT));
  return true;
}

void HttpServer::stop() {
  if (stream_server_ != nullptr) {
    httpd_stop(stream_server_);
    stream_server_ = nullptr;
  }
  if (control_server_ != nullptr) {
    httpd_stop(control_server_);
    control_server_ = nullptr;
  }
}

bool HttpServer::registerHandler(httpd_handle_t server, const char* uri,
                                 httpd_method_t method, Handler handler) {
  httpd_uri_t definition{};
  definition.uri = uri;
  definition.method = method;
  definition.handler = handler;
  definition.user_ctx = this;
  const esp_err_t result = httpd_register_uri_handler(server, &definition);
  if (result != ESP_OK) {
    YILIAN_LOGE(kTag, "接口注册失败: %s, method=%d, error=0x%04X", uri,
                static_cast<int>(method), static_cast<unsigned>(result));
    return false;
  }
  return true;
}

HttpServer* HttpServer::self(httpd_req_t* req) {
  return static_cast<HttpServer*>(req->user_ctx);
}

esp_err_t HttpServer::handleIndex(httpd_req_t* req) {
  static const char page[] PROGMEM = R"HTML(<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>衣联智感 ESP32-CAM</title><style>body{font-family:sans-serif;max-width:760px;margin:2rem auto;padding:0 1rem;background:#111;color:#eee}img{max-width:100%;border-radius:8px}a{color:#72b7ff}</style></head>
<body><h1>衣联智感 ESP32-CAM</h1><p><a href="/health">health</a> · <a href="/config">config</a> · <a href="/capture">capture</a></p><img src="/stream" alt="MJPEG stream"><p>配置与补光 POST 需要 X-API-Key；读取接口仅应在可信局域网使用。</p></body></html>)HTML";
  httpd_resp_set_type(req, "text/html; charset=utf-8");
  setCommonHeaders(req);
  return httpd_resp_send(req, page, HTTPD_RESP_USE_STRLEN);
}

esp_err_t HttpServer::handleCapture(httpd_req_t* req) {
  HttpServer* server = self(req);
  AcquiredFrame acquired =
      server->camera_.acquireFrame(YILIAN_CAPTURE_LOCK_TIMEOUT_MS);
  if (acquired.status != FrameAcquireStatus::kOk) {
    g_metrics.recordHttpCapture(false);
    if (acquired.status == FrameAcquireStatus::kBusy) {
      return server->sendJsonError(req, "429 Too Many Requests", "camera_busy",
                                   "camera is serving another request", "1");
    }
    if (acquired.status == FrameAcquireStatus::kNotInitialized) {
      return server->sendJsonError(req, "503 Service Unavailable",
                                   "camera_not_initialized",
                                   "camera recovery is pending", "5");
    }
    return server->sendJsonError(req, "500 Internal Server Error",
                                 "capture_failed", "camera returned no frame");
  }

  char capture_time[16];
  char jpeg_size[16];
  snprintf(capture_time, sizeof(capture_time), "%u",
           static_cast<unsigned>(acquired.capture_ms));
  snprintf(jpeg_size, sizeof(jpeg_size), "%u",
           static_cast<unsigned>(acquired.frame->len));
  httpd_resp_set_type(req, "image/jpeg");
  httpd_resp_set_hdr(req, "Content-Disposition", "inline; filename=capture.jpg");
  httpd_resp_set_hdr(req, "X-Capture-Time-Ms", capture_time);
  httpd_resp_set_hdr(req, "X-JPEG-Size", jpeg_size);
  setCommonHeaders(req);
  const esp_err_t result = httpd_resp_send(
      req, reinterpret_cast<const char*>(acquired.frame->buf),
      acquired.frame->len);
  server->camera_.releaseFrame(acquired.frame);
  g_metrics.recordHttpCapture(result == ESP_OK);
  return result;
}

esp_err_t HttpServer::handleStreamRedirect(httpd_req_t* req) {
  HttpServer* server = self(req);
  if (server->stream_server_ == nullptr) {
    return server->sendJsonError(req, "503 Service Unavailable",
                                 "stream_server_unavailable",
                                 "MJPEG server did not start", "5");
  }
  const String fallback_ip = server->wifi_.activeIp().toString();
  // AP+STA 同开时，以客户端实际访问的 Host 为准，避免 AP 客户端被重定向
  // 到它无法访问的 STA 地址。Host 经过白名单校验后才进入响应头。
  const String host = requestHostWithoutPort(req, fallback_ip);
  const String location = String("http://") + host + ":" +
                          String(YILIAN_STREAM_PORT) + "/stream";
  httpd_resp_set_status(req, "302 Found");
  httpd_resp_set_hdr(req, "Location", location.c_str());
  setCommonHeaders(req);
  return httpd_resp_send(req, nullptr, 0);
}

esp_err_t HttpServer::handleStream(httpd_req_t* req) {
  HttpServer* server = self(req);
  if (!server->camera_.initialized()) {
    return server->sendJsonError(req, "503 Service Unavailable",
                                 "camera_not_initialized",
                                 "camera recovery is pending", "5");
  }
  if (server->stream_slot_ == nullptr ||
      xSemaphoreTake(server->stream_slot_, 0) != pdTRUE) {
    return server->sendJsonError(req, "429 Too Many Requests", "stream_busy",
                                 "only one MJPEG client is allowed", "2");
  }

  server->stream_active_ = true;
  YILIAN_LOGI(kTag, "MJPEG 客户端已连接");
  httpd_resp_set_type(req, kStreamContentType);
  setCommonHeaders(req);

  esp_err_t result = ESP_OK;
  uint8_t consecutive_failures = 0;
  while (result == ESP_OK) {
    AcquiredFrame acquired =
        server->camera_.acquireFrame(YILIAN_CAPTURE_LOCK_TIMEOUT_MS);
    if (acquired.status != FrameAcquireStatus::kOk) {
      ++consecutive_failures;
      if (acquired.status == FrameAcquireStatus::kNotInitialized ||
          consecutive_failures >= YILIAN_MAX_CONSECUTIVE_CAPTURE_FAILURES) {
        break;
      }
      vTaskDelay(pdMS_TO_TICKS(200));
      continue;
    }
    consecutive_failures = 0;

    char part_header[160];
    const int header_length = snprintf(
        part_header, sizeof(part_header),
        "\r\n--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %u\r\n"
        "X-Capture-Time-Ms: %u\r\n\r\n",
        static_cast<unsigned>(acquired.frame->len),
        static_cast<unsigned>(acquired.capture_ms));
    if (header_length <= 0 ||
        static_cast<size_t>(header_length) >= sizeof(part_header)) {
      result = ESP_FAIL;
    } else {
      result = httpd_resp_send_chunk(req, part_header, header_length);
    }
    if (result == ESP_OK) {
      result = httpd_resp_send_chunk(
          req, reinterpret_cast<const char*>(acquired.frame->buf),
          acquired.frame->len);
    }
    server->camera_.releaseFrame(acquired.frame);
    g_metrics.recordStreamFrame(result == ESP_OK);
    if (result == ESP_OK) {
      vTaskDelay(pdMS_TO_TICKS(YILIAN_STREAM_FRAME_DELAY_MS));
    }
  }

  if (result == ESP_OK) {
    httpd_resp_send_chunk(req, nullptr, 0);
  }
  server->stream_active_ = false;
  xSemaphoreGive(server->stream_slot_);
  YILIAN_LOGI(kTag, "MJPEG 客户端已断开");
  return result;
}

esp_err_t HttpServer::handleHealth(httpd_req_t* req) {
  HttpServer* server = self(req);
  const MetricsSnapshot metrics = g_metrics.snapshot();
  StaticJsonDocument<2048> document;
  document["device_id"] = deviceId();
  document["firmware_version"] = YILIAN_FIRMWARE_VERSION;
  document["uptime_ms"] =
      static_cast<uint64_t>(esp_timer_get_time()) / 1000ULL;
  document["wifi_connected"] = server->wifi_.staConnected();
  document["network_mode"] = server->wifi_.modeName();
  document["ip"] = server->wifi_.activeIp().toString();
  if (server->wifi_.staConnected()) {
    document["wifi_rssi"] = server->wifi_.rssi();
  } else {
    document["wifi_rssi"] = nullptr;
  }
  document["psram_available"] = server->camera_.psramAvailable();
  document["psram_total"] = ESP.getPsramSize();
  document["psram_free"] = ESP.getFreePsram();
  document["free_heap"] = ESP.getFreeHeap();
  document["min_free_heap"] = ESP.getMinFreeHeap();
  document["camera_initialized"] = server->camera_.initialized();
  const String camera_error = server->camera_.lastError();
  if (camera_error.length()) {
    document["camera_last_error"] = camera_error;
  } else {
    document["camera_last_error"] = nullptr;
  }
  document["stream_client_active"] = server->stream_active_;

  JsonObject stats = document.createNestedObject("statistics");
  stats["capture_attempts"] = metrics.capture_attempts;
  stats["capture_successes"] = metrics.capture_successes;
  stats["capture_failures"] = metrics.capture_failures;
  stats["capture_busy"] = metrics.capture_busy;
  stats["capture_bytes"] = metrics.capture_bytes;
  stats["capture_total_ms"] = metrics.capture_total_ms;
  stats["last_capture_ms"] = metrics.last_capture_ms;
  stats["last_jpeg_bytes"] = metrics.last_jpeg_bytes;
  if (metrics.capture_successes > 0) {
    stats["average_capture_ms"] =
        static_cast<float>(metrics.capture_total_ms) /
        static_cast<float>(metrics.capture_successes);
  } else {
    stats["average_capture_ms"] = nullptr;
  }
  const uint32_t observation_ms =
      metrics.last_capture_at_ms - metrics.first_capture_at_ms;
  if (metrics.capture_successes > 1 && observation_ms > 0) {
    stats["observed_capture_fps"] =
        (static_cast<float>(metrics.capture_successes - 1) * 1000.0F) /
        static_cast<float>(observation_ms);
  } else {
    stats["observed_capture_fps"] = nullptr;
  }
  stats["http_capture_successes"] = metrics.http_capture_successes;
  stats["http_capture_failures"] = metrics.http_capture_failures;
  stats["stream_frames"] = metrics.stream_frames;
  stats["stream_send_failures"] = metrics.stream_send_failures;
  stats["wifi_disconnects"] = metrics.wifi_disconnects;
  stats["wifi_reconnects"] = metrics.wifi_reconnects;
  stats["camera_reinitializations"] = metrics.camera_reinitializations;

  String body;
  body.reserve(1536);
  serializeJson(document, body);
  httpd_resp_set_type(req, "application/json; charset=utf-8");
  setCommonHeaders(req);
  return httpd_resp_send(req, body.c_str(), body.length());
}

esp_err_t HttpServer::handleGetConfig(httpd_req_t* req) {
  return self(req)->sendConfigResponse(req);
}

esp_err_t HttpServer::handlePostConfig(httpd_req_t* req) {
  HttpServer* server = self(req);
  if (!server->authorizeMutation(req)) {
    return ESP_OK;
  }

  char body[YILIAN_MAX_POST_BODY_BYTES + 1];
  String receive_error;
  if (!server->receiveBody(req, body, sizeof(body), receive_error)) {
    const char* status = receive_error == "request_body_too_large"
                             ? "413 Payload Too Large"
                             : "400 Bad Request";
    return server->sendJsonError(req, status, receive_error.c_str(),
                                 "invalid JSON request body");
  }
  StaticJsonDocument<512> document;
  const DeserializationError parse_error = deserializeJson(document, body);
  if (parse_error || !document.is<JsonObject>()) {
    return server->sendJsonError(req, "400 Bad Request", "invalid_json",
                                 "body must be a JSON object");
  }
  JsonObject object = document.as<JsonObject>();
  for (JsonPair pair : object) {
    if (!isAllowedConfigKey(pair.key().c_str())) {
      return server->sendJsonError(req, "400 Bad Request", "unknown_field",
                                   pair.key().c_str());
    }
  }

  CameraSettingsPatch patch;
  bool has_any_field = false;
  if (object.containsKey("frame_size")) {
    if (!object["frame_size"].is<const char*>() ||
        !CameraManager::frameSizeFromName(
            String(object["frame_size"].as<const char*>()), patch.frame_size)) {
      return server->sendJsonError(req, "422 Unprocessable Entity",
                                   "invalid_frame_size",
                                   "frame_size must be QVGA, VGA, or SVGA");
    }
    patch.has_frame_size = true;
    has_any_field = true;
  }
  if (object.containsKey("jpeg_quality")) {
    if (!object["jpeg_quality"].is<int>()) {
      return server->sendJsonError(req, "422 Unprocessable Entity",
                                   "invalid_jpeg_quality",
                                   "jpeg_quality must be an integer");
    }
    patch.jpeg_quality = object["jpeg_quality"].as<int>();
    patch.has_jpeg_quality = true;
    has_any_field = true;
  }
  if (object.containsKey("brightness")) {
    if (!object["brightness"].is<int>()) {
      return server->sendJsonError(req, "422 Unprocessable Entity",
                                   "invalid_brightness",
                                   "brightness must be an integer");
    }
    patch.brightness = object["brightness"].as<int>();
    patch.has_brightness = true;
    has_any_field = true;
  }
  if (object.containsKey("contrast")) {
    if (!object["contrast"].is<int>()) {
      return server->sendJsonError(req, "422 Unprocessable Entity",
                                   "invalid_contrast",
                                   "contrast must be an integer");
    }
    patch.contrast = object["contrast"].as<int>();
    patch.has_contrast = true;
    has_any_field = true;
  }
  if (object.containsKey("horizontal_mirror")) {
    if (!object["horizontal_mirror"].is<bool>()) {
      return server->sendJsonError(req, "422 Unprocessable Entity",
                                   "invalid_horizontal_mirror",
                                   "horizontal_mirror must be boolean");
    }
    patch.horizontal_mirror = object["horizontal_mirror"].as<bool>();
    patch.has_horizontal_mirror = true;
    has_any_field = true;
  }
  if (object.containsKey("vertical_flip")) {
    if (!object["vertical_flip"].is<bool>()) {
      return server->sendJsonError(req, "422 Unprocessable Entity",
                                   "invalid_vertical_flip",
                                   "vertical_flip must be boolean");
    }
    patch.vertical_flip = object["vertical_flip"].as<bool>();
    patch.has_vertical_flip = true;
    has_any_field = true;
  }
  if (!has_any_field) {
    return server->sendJsonError(req, "400 Bad Request", "empty_patch",
                                 "provide at least one supported field");
  }

  String update_error;
  if (!server->camera_.updateSettings(patch, update_error)) {
    const bool unavailable = update_error == "camera_busy" ||
                             update_error == "camera_not_initialized";
    const bool validation_error =
        update_error.startsWith("jpeg_") ||
        update_error.startsWith("brightness_") ||
        update_error.startsWith("frame_size_");
    return server->sendJsonError(
        req,
        unavailable ? "503 Service Unavailable"
                    : validation_error ? "422 Unprocessable Entity"
                                       : "500 Internal Server Error",
        update_error.c_str(), "camera settings were not changed",
        unavailable ? "2" : nullptr);
  }
  return server->sendConfigResponse(req);
}

esp_err_t HttpServer::handleGetLight(httpd_req_t* req) {
  return self(req)->sendLightResponse(req);
}

esp_err_t HttpServer::handlePostLight(httpd_req_t* req) {
  HttpServer* server = self(req);
  if (!server->light_.supported()) {
    return server->sendJsonError(req, "501 Not Implemented",
                                 "light_not_supported_by_build",
                                 "enable and verify light hardware first");
  }
  if (!server->authorizeMutation(req)) {
    return ESP_OK;
  }

  char body[YILIAN_MAX_POST_BODY_BYTES + 1];
  String receive_error;
  if (!server->receiveBody(req, body, sizeof(body), receive_error)) {
    const char* status = receive_error == "request_body_too_large"
                             ? "413 Payload Too Large"
                             : "400 Bad Request";
    return server->sendJsonError(req, status, receive_error.c_str(),
                                 "invalid JSON request body");
  }
  StaticJsonDocument<256> document;
  const DeserializationError parse_error = deserializeJson(document, body);
  if (parse_error || !document.is<JsonObject>()) {
    return server->sendJsonError(req, "400 Bad Request", "invalid_json",
                                 "body must be a JSON object");
  }
  JsonObject object = document.as<JsonObject>();
  for (JsonPair pair : object) {
    if (!isAllowedLightKey(pair.key().c_str())) {
      return server->sendJsonError(req, "400 Bad Request", "unknown_field",
                                   pair.key().c_str());
    }
  }
  if (!object.containsKey("enabled") || !object["enabled"].is<bool>()) {
    return server->sendJsonError(req, "422 Unprocessable Entity",
                                 "invalid_enabled",
                                 "enabled boolean is required");
  }
  LightState current = server->light_.state();
  int brightness = current.brightness;
  if (object.containsKey("brightness")) {
    if (!object["brightness"].is<int>()) {
      return server->sendJsonError(req, "422 Unprocessable Entity",
                                   "invalid_brightness",
                                   "brightness must be an integer");
    }
    brightness = object["brightness"].as<int>();
  }
  String light_error;
  if (!server->light_.set(object["enabled"].as<bool>(), brightness,
                          light_error)) {
    return server->sendJsonError(req, "422 Unprocessable Entity",
                                 light_error.c_str(),
                                 "light state was not changed");
  }
  return server->sendLightResponse(req);
}

bool HttpServer::receiveBody(httpd_req_t* req, char* buffer, size_t capacity,
                             String& error) const {
  if (req->content_len == 0) {
    error = "request_body_required";
    return false;
  }
  if (req->content_len >= capacity) {
    error = "request_body_too_large";
    return false;
  }
  size_t received = 0;
  uint8_t timeout_count = 0;
  while (received < req->content_len) {
    const int result = httpd_req_recv(
        req, buffer + received, req->content_len - received);
    if (result == HTTPD_SOCK_ERR_TIMEOUT && timeout_count++ < 2) {
      continue;
    }
    if (result <= 0) {
      error = "request_body_receive_failed";
      return false;
    }
    received += static_cast<size_t>(result);
  }
  buffer[received] = '\0';
  error = "";
  return true;
}

bool HttpServer::authorizeMutation(httpd_req_t* req) {
  const size_t expected_length = strlen(YILIAN_API_TOKEN);
  if (!YILIAN_ALLOW_MUTATIONS || expected_length < 12) {
    sendJsonError(req, "403 Forbidden", "mutations_disabled",
                  "set a private API token and explicitly enable mutations");
    return false;
  }

  const size_t supplied_length =
      httpd_req_get_hdr_value_len(req, "X-API-Key");
  if (supplied_length != expected_length || supplied_length >= 128) {
    sendJsonError(req, "401 Unauthorized", "invalid_api_key",
                  "a valid X-API-Key header is required");
    return false;
  }
  char supplied[128];
  if (httpd_req_get_hdr_value_str(req, "X-API-Key", supplied,
                                  sizeof(supplied)) != ESP_OK ||
      !constantTimeEquals(supplied, YILIAN_API_TOKEN, expected_length)) {
    sendJsonError(req, "401 Unauthorized", "invalid_api_key",
                  "a valid X-API-Key header is required");
    return false;
  }
  return true;
}

esp_err_t HttpServer::sendJsonError(httpd_req_t* req, const char* status,
                                    const char* code, const char* message,
                                    const char* retry_after) const {
  StaticJsonDocument<256> document;
  document["ok"] = false;
  document["error"] = code;
  document["message"] = message;
  String body;
  serializeJson(document, body);
  httpd_resp_set_status(req, status);
  httpd_resp_set_type(req, "application/json; charset=utf-8");
  if (retry_after != nullptr) {
    httpd_resp_set_hdr(req, "Retry-After", retry_after);
  }
  setCommonHeaders(req);
  return httpd_resp_send(req, body.c_str(), body.length());
}

esp_err_t HttpServer::sendConfigResponse(httpd_req_t* req) const {
  const CameraSettings settings = camera_.settings();
  StaticJsonDocument<1024> document;
  document["frame_size"] = CameraManager::frameSizeName(settings.frame_size);
  document["jpeg_quality"] = settings.jpeg_quality;
  document["brightness"] = settings.brightness;
  document["contrast"] = settings.contrast;
  document["horizontal_mirror"] = settings.horizontal_mirror;
  document["vertical_flip"] = settings.vertical_flip;
  document["pixel_format"] = "JPEG";
  document["psram_available"] = camera_.psramAvailable();
  document["mutations_enabled"] =
      YILIAN_ALLOW_MUTATIONS && strlen(YILIAN_API_TOKEN) >= 12;
  document["runtime_changes_persist_after_reboot"] = false;
  JsonArray sizes = document.createNestedArray("supported_frame_sizes");
  sizes.add("QVGA");
  sizes.add("VGA");
  if (camera_.psramAvailable()) {
    sizes.add("SVGA");
  }
  String body;
  serializeJson(document, body);
  httpd_resp_set_type(req, "application/json; charset=utf-8");
  setCommonHeaders(req);
  return httpd_resp_send(req, body.c_str(), body.length());
}

esp_err_t HttpServer::sendLightResponse(httpd_req_t* req) const {
  const LightState state = light_.state();
  StaticJsonDocument<384> document;
  document["supported"] = state.supported;
  document["enabled"] = state.enabled;
  document["brightness"] = state.brightness;
  document["max_brightness"] = state.max_brightness;
  document["remaining_on_ms"] = state.remaining_on_ms;
  document["gpio"] = state.supported ? YILIAN_LIGHT_GPIO : -1;
  String body;
  serializeJson(document, body);
  httpd_resp_set_type(req, "application/json; charset=utf-8");
  setCommonHeaders(req);
  return httpd_resp_send(req, body.c_str(), body.length());
}

esp_err_t HttpServer::handleNotFound(httpd_req_t* req,
                                     httpd_err_code_t error) {
  (void)error;
  // ESP-IDF 明确不保证 error handler 中 req->user_ctx 有效，不能调用 self(req)。
  static const char body[] =
      "{\"ok\":false,\"error\":\"not_found\","
      "\"message\":\"unknown endpoint\"}";
  httpd_resp_set_status(req, "404 Not Found");
  httpd_resp_set_type(req, "application/json; charset=utf-8");
  setCommonHeaders(req);
  return httpd_resp_send(req, body, HTTPD_RESP_USE_STRLEN);
}
}  // namespace yilian
