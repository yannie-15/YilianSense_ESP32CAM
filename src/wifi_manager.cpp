#include "wifi_manager.h"

#include <cstring>

#include "app_config.h"
#include "device_identity.h"
#include "log.h"
#include "runtime_metrics.h"

namespace yilian {
namespace {
constexpr char kTag[] = "wifi";

bool deadlineReached(uint32_t now, uint32_t deadline) {
  return static_cast<int32_t>(now - deadline) >= 0;
}
}  // namespace

void WifiManager::begin() {
  retry_delay_ms_ = YILIAN_WIFI_RETRY_MIN_MS;
  WiFi.persistent(false);
  WiFi.setAutoReconnect(false);
  WiFi.setSleep(false);

  if (strlen(YILIAN_WIFI_SSID) == 0) {
    YILIAN_LOGW(kTag, "未配置 STA SSID，不尝试连接路由器");
    if (YILIAN_ENABLE_AP_FALLBACK) {
      startFallbackAp();
    }
    return;
  }
  startStaAttempt();
}

void WifiManager::service() {
  const uint32_t now = millis();
  const bool connected_now = WiFi.status() == WL_CONNECTED;

  if (connected_now) {
    sta_attempt_active_ = false;
    if (!sta_was_connected_) {
      if (ever_connected_) {
        g_metrics.recordWifiReconnect();
      }
      ever_connected_ = true;
      sta_was_connected_ = true;
      retry_delay_ms_ = YILIAN_WIFI_RETRY_MIN_MS;
      const String ip = WiFi.localIP().toString();
      YILIAN_LOGI(kTag, "STA 已连接: IP=%s, RSSI=%d dBm", ip.c_str(),
                  WiFi.RSSI());
      if (ap_active_ && !YILIAN_KEEP_AP_WHEN_STA_CONNECTED) {
        stopFallbackAp();
      }
    }
    return;
  }

  if (sta_was_connected_) {
    sta_was_connected_ = false;
    g_metrics.recordWifiDisconnect();
    YILIAN_LOGW(kTag, "STA 连接已断开，将自动重连");
    WiFi.disconnect(false, false);
    if (YILIAN_ENABLE_AP_FALLBACK) {
      startFallbackAp();
    }
    next_attempt_ms_ = now + retry_delay_ms_;
  }

  if (strlen(YILIAN_WIFI_SSID) == 0) {
    return;
  }

  if (sta_attempt_active_ &&
      static_cast<uint32_t>(now - attempt_started_ms_) >=
          YILIAN_WIFI_CONNECT_TIMEOUT_MS) {
    sta_attempt_active_ = false;
    WiFi.disconnect(false, false);
    YILIAN_LOGW(kTag, "STA 本次连接超时，%u ms 后重试",
                static_cast<unsigned>(retry_delay_ms_));
    if (YILIAN_ENABLE_AP_FALLBACK) {
      startFallbackAp();
    }
    next_attempt_ms_ = now + retry_delay_ms_;
    retry_delay_ms_ = nextBackoff(retry_delay_ms_);
  }

  if (!sta_attempt_active_ && deadlineReached(now, next_attempt_ms_)) {
    startStaAttempt();
  }
}

void WifiManager::startStaAttempt() {
  if (strlen(YILIAN_WIFI_SSID) == 0) {
    return;
  }
  WiFi.mode(ap_active_ ? WIFI_AP_STA : WIFI_STA);
  YILIAN_LOGI(kTag, "开始连接 2.4 GHz STA: SSID=%s", YILIAN_WIFI_SSID);
  WiFi.begin(YILIAN_WIFI_SSID, YILIAN_WIFI_PASSWORD);
  attempt_started_ms_ = millis();
  sta_attempt_active_ = true;
}

bool WifiManager::startFallbackAp() {
  if (ap_active_) {
    return true;
  }
  const size_t password_length = strlen(YILIAN_AP_PASSWORD);
  if (password_length < 8 || password_length > 63) {
    YILIAN_LOGE(kTag, "AP 密码必须为 8~63 字符，拒绝启动开放热点");
    return false;
  }
  WiFi.mode(sta_attempt_active_ ? WIFI_AP_STA : WIFI_AP);
  const String ssid = defaultApSsid();
  if (!WiFi.softAP(ssid.c_str(), YILIAN_AP_PASSWORD)) {
    YILIAN_LOGE(kTag, "备用 AP 启动失败");
    return false;
  }
  ap_active_ = true;
  const String ip = WiFi.softAPIP().toString();
  YILIAN_LOGW(kTag, "备用 AP 已启动: SSID=%s, IP=%s", ssid.c_str(),
              ip.c_str());
  return true;
}

void WifiManager::stopFallbackAp() {
  if (!ap_active_) {
    return;
  }
  WiFi.softAPdisconnect(false);
  ap_active_ = false;
  WiFi.mode(WIFI_STA);
  YILIAN_LOGI(kTag, "STA 已恢复，备用 AP 已关闭");
}

uint32_t WifiManager::nextBackoff(uint32_t current) const {
  if (current < YILIAN_WIFI_RETRY_MIN_MS) {
    return YILIAN_WIFI_RETRY_MIN_MS;
  }
  const uint32_t doubled = current > (YILIAN_WIFI_RETRY_MAX_MS / 2)
                               ? YILIAN_WIFI_RETRY_MAX_MS
                               : current * 2;
  return min(doubled, static_cast<uint32_t>(YILIAN_WIFI_RETRY_MAX_MS));
}

bool WifiManager::staConnected() const {
  return WiFi.status() == WL_CONNECTED;
}

IPAddress WifiManager::activeIp() const {
  if (staConnected()) {
    return WiFi.localIP();
  }
  if (ap_active_) {
    return WiFi.softAPIP();
  }
  return IPAddress(0, 0, 0, 0);
}

int32_t WifiManager::rssi() const {
  return staConnected() ? WiFi.RSSI() : 0;
}

const char* WifiManager::modeName() const {
  if (staConnected() && ap_active_) return "AP+STA";
  if (staConnected()) return "STA";
  if (ap_active_) return "AP";
  return "OFFLINE";
}
}  // namespace yilian
