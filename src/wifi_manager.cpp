#include "wifi_manager.h"

#include <cstring>

#include "app_config.h"
#include "log.h"
#include "runtime_metrics.h"

namespace yilian {
namespace {
constexpr char kTag[] = "wifi";

bool deadlineReached(uint32_t now, uint32_t deadline) {
  return static_cast<int32_t>(now - deadline) >= 0;
}

void wipe(char* buffer, size_t size) {
  volatile char* cursor = buffer;
  while (size-- > 0) *cursor++ = 0;
}
}  // namespace

void WifiManager::begin() {
  retry_delay_ms_ = YILIAN_WIFI_RETRY_MIN_MS;
  // Set RAM storage before the first Wi-Fi initialization. Never load an old
  // saved network or write runtime credentials to flash.
  WiFi.persistent(false);
  WiFi.setAutoReconnect(false);
  WiFi.mode(WIFI_OFF);
}

bool WifiManager::configure(const char* ssid, const char* password) {
  const size_t ssid_length = strlen(ssid);
  const size_t password_length = strlen(password);
  if (ssid_length == 0 || ssid_length > 32 || password_length < 8 ||
      password_length > 63) {
    return false;
  }
  // Reconfiguring just the receiver address need not disrupt an existing link.
  if (strcmp(ssid_, ssid) == 0 && strcmp(password_, password) == 0 &&
      staConnected()) {
    return true;
  }
  clear();
  strlcpy(ssid_, ssid, sizeof(ssid_));
  strlcpy(password_, password, sizeof(password_));
  retry_delay_ms_ = YILIAN_WIFI_RETRY_MIN_MS;
  startStaAttempt();
  return true;
}

void WifiManager::clear() {
  if (WiFi.getMode() != WIFI_OFF) {
    WiFi.disconnect(true, true);  // RAM configuration only (persistent=false).
  }
  sta_attempt_active_ = false;
  sta_was_connected_ = false;
  ever_connected_ = false;
  next_attempt_ms_ = 0;
  wipe(ssid_, sizeof(ssid_));
  wipe(password_, sizeof(password_));
}

void WifiManager::service() {
  if (ssid_[0] == '\0') return;
  const uint32_t now = millis();
  const bool connected_now = WiFi.status() == WL_CONNECTED;
  if (connected_now) {
    sta_attempt_active_ = false;
    if (!sta_was_connected_) {
      if (ever_connected_) g_metrics.recordWifiReconnect();
      ever_connected_ = true;
      sta_was_connected_ = true;
      retry_delay_ms_ = YILIAN_WIFI_RETRY_MIN_MS;
      YILIAN_LOGI(kTag, "Hotspot connected");
    }
    return;
  }
  if (sta_was_connected_) {
    sta_was_connected_ = false;
    g_metrics.recordWifiDisconnect();
    YILIAN_LOGW(kTag, "Hotspot disconnected; reconnecting");
    WiFi.disconnect(false, false);
    next_attempt_ms_ = now + retry_delay_ms_;
  }
  if (sta_attempt_active_ &&
      static_cast<uint32_t>(now - attempt_started_ms_) >=
          YILIAN_WIFI_CONNECT_TIMEOUT_MS) {
    sta_attempt_active_ = false;
    WiFi.disconnect(false, false);
    YILIAN_LOGW(kTag, "Hotspot connection timeout; retrying");
    next_attempt_ms_ = now + retry_delay_ms_;
    retry_delay_ms_ = nextBackoff(retry_delay_ms_);
  }
  if (!sta_attempt_active_ && deadlineReached(now, next_attempt_ms_)) {
    startStaAttempt();
  }
}

void WifiManager::startStaAttempt() {
  if (ssid_[0] == '\0') return;
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  // Never print the SSID or password, including on a failed connection.
  WiFi.begin(ssid_, password_);
  attempt_started_ms_ = millis();
  sta_attempt_active_ = true;
}

uint32_t WifiManager::nextBackoff(uint32_t current) const {
  if (current < YILIAN_WIFI_RETRY_MIN_MS) return YILIAN_WIFI_RETRY_MIN_MS;
  const uint32_t doubled = current > (YILIAN_WIFI_RETRY_MAX_MS / 2)
                               ? YILIAN_WIFI_RETRY_MAX_MS
                               : current * 2;
  return min(doubled, static_cast<uint32_t>(YILIAN_WIFI_RETRY_MAX_MS));
}

bool WifiManager::staConnected() const {
  return WiFi.status() == WL_CONNECTED;
}

IPAddress WifiManager::activeIp() const {
  return staConnected() ? WiFi.localIP() : IPAddress(0, 0, 0, 0);
}

int32_t WifiManager::rssi() const {
  return staConnected() ? WiFi.RSSI() : 0;
}

const char* WifiManager::modeName() const {
  return staConnected() ? "STA" : "OFFLINE";
}
}  // namespace yilian
