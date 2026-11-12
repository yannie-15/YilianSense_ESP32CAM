#include <Arduino.h>
#include <ESP.h>

#include "app_config.h"
#include "camera_manager.h"
#include "device_identity.h"
#include "http_server.h"
#include "light_controller.h"
#include "log.h"
#include "runtime_metrics.h"
#include "wifi_manager.h"

namespace {
constexpr char kTag[] = "main";
yilian::CameraManager camera;
yilian::WifiManager wifi;
yilian::LightController light;
yilian::HttpServer http(camera, wifi, light);
uint32_t last_status_log_ms = 0;

void logPeriodicStatus() {
  const uint32_t now = millis();
  if (static_cast<uint32_t>(now - last_status_log_ms) < 30000UL) {
    return;
  }
  last_status_log_ms = now;
  const yilian::MetricsSnapshot metrics = yilian::g_metrics.snapshot();
  const String ip = wifi.activeIp().toString();
  YILIAN_LOGI(
      kTag,
      "状态: uptime=%u ms mode=%s ip=%s rssi=%d heap=%u min_heap=%u "
      "camera=%s capture=%u/%u fail=%u last=%u ms/%u B stream_frames=%u",
      static_cast<unsigned>(now), wifi.modeName(), ip.c_str(), wifi.rssi(),
      static_cast<unsigned>(ESP.getFreeHeap()),
      static_cast<unsigned>(ESP.getMinFreeHeap()),
      camera.initialized() ? "ready" : "recovering",
      static_cast<unsigned>(metrics.capture_successes),
      static_cast<unsigned>(metrics.capture_attempts),
      static_cast<unsigned>(metrics.capture_failures),
      static_cast<unsigned>(metrics.last_capture_ms),
      static_cast<unsigned>(metrics.last_jpeg_bytes),
      static_cast<unsigned>(metrics.stream_frames));
}
}  // namespace

void setup() {
  Serial.begin(115200);
  Serial.setDebugOutput(true);
  delay(300);
  Serial.println();
  Serial.println("============================================================");
  Serial.println("衣联智感 ESP32-CAM 固件启动");
  Serial.println("============================================================");
  YILIAN_LOGI(kTag, "firmware=%s device_id=%s", YILIAN_FIRMWARE_VERSION,
              yilian::deviceId().c_str());
  YILIAN_LOGI(kTag, "目标板型=AI-Thinker ESP32-CAM, 目标传感器=OV2640");
#if YILIAN_USING_PRIVATE_CONFIG
  YILIAN_LOGI(kTag, "配置来源: include/yilian_config.h（私有配置）");
#else
  YILIAN_LOGW(kTag,
              "配置来源: config.example.h；当前为 AP 开发默认值，副作用接口关闭");
#endif

  light.begin();
  camera.begin();
  wifi.begin();
  if (!http.begin()) {
    YILIAN_LOGE(kTag,
                "HTTP 服务未完全启动；请查看前序错误。控制接口可能仍可用");
  }
  YILIAN_LOGI(kTag,
              "初始化阶段结束；读取接口只应在可信局域网使用，禁止公网端口映射");
}

void loop() {
  wifi.service();
  camera.service();
  light.service();
  logPeriodicStatus();

  // 保持 loop 和 Idle task 可调度；使用框架默认 Task WDT，不在此重配置全局 WDT。
  delay(10);
}
