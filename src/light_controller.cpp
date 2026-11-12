#include "light_controller.h"

#include "app_config.h"
#include "log.h"

namespace yilian {
namespace {
constexpr char kTag[] = "light";
constexpr uint8_t kLedcChannel = 7;
constexpr uint32_t kLedcFrequencyHz = 5000;
constexpr uint8_t kLedcResolutionBits = 8;
#if YILIAN_ENABLE_LIGHT
static_assert(YILIAN_LIGHT_MAX_BRIGHTNESS >= 1 &&
                  YILIAN_LIGHT_MAX_BRIGHTNESS <= 255,
              "YILIAN_LIGHT_MAX_BRIGHTNESS must be in 1..255");
#endif
}  // namespace

void LightController::begin() {
  if (mutex_ == nullptr) {
    mutex_ = xSemaphoreCreateMutex();
  }
#if YILIAN_ENABLE_LIGHT
  ledcSetup(kLedcChannel, kLedcFrequencyHz, kLedcResolutionBits);
  ledcAttachPin(YILIAN_LIGHT_GPIO, kLedcChannel);
  writeOutput(0);
  YILIAN_LOGI(kTag, "补光模块已启用: GPIO=%d, 最大亮度=%u, 自动关闭=%u ms",
              YILIAN_LIGHT_GPIO,
              static_cast<unsigned>(YILIAN_LIGHT_MAX_BRIGHTNESS),
              static_cast<unsigned>(YILIAN_LIGHT_MAX_ON_MS));
#else
  YILIAN_LOGI(kTag, "补光模块未编译启用（这是默认安全配置）");
#endif
}

void LightController::service() {
#if YILIAN_ENABLE_LIGHT
  if (mutex_ == nullptr || xSemaphoreTake(mutex_, 0) != pdTRUE) {
    return;
  }
  if (enabled_ &&
      static_cast<uint32_t>(millis() - enabled_at_ms_) >=
          YILIAN_LIGHT_MAX_ON_MS) {
    enabled_ = false;
    writeOutput(0);
    YILIAN_LOGW(kTag, "达到最长点亮时间，补光灯已自动关闭");
  }
  xSemaphoreGive(mutex_);
#endif
}

bool LightController::set(bool enabled, int brightness, String& error) {
#if !YILIAN_ENABLE_LIGHT
  (void)enabled;
  (void)brightness;
  error = "light_not_supported_by_build";
  return false;
#else
  if (brightness < 0 || brightness > 100) {
    error = "brightness_out_of_safe_range";
    return false;
  }
  if (enabled && brightness == 0) {
    error = "enabled_light_requires_nonzero_brightness";
    return false;
  }
  if (mutex_ == nullptr ||
      xSemaphoreTake(mutex_, pdMS_TO_TICKS(500)) != pdTRUE) {
    error = "light_busy";
    return false;
  }
  enabled_ = enabled;
  brightness_ = static_cast<uint8_t>(brightness);
  if (enabled_) {
    enabled_at_ms_ = millis();
    writeOutput(brightness_);
  } else {
    writeOutput(0);
  }
  xSemaphoreGive(mutex_);
  error = "";
  YILIAN_LOGI(kTag, "补光灯: enabled=%s, brightness=%u",
              enabled_ ? "true" : "false",
              static_cast<unsigned>(brightness_));
  return true;
#endif
}

LightState LightController::state() const {
  LightState result{supported(), false, 0, 100, 0};
#if YILIAN_ENABLE_LIGHT
  if (mutex_ != nullptr &&
      xSemaphoreTake(mutex_, pdMS_TO_TICKS(100)) == pdTRUE) {
    result.enabled = enabled_;
    result.brightness = brightness_;
    if (enabled_) {
      const uint32_t elapsed = millis() - enabled_at_ms_;
      result.remaining_on_ms = elapsed >= YILIAN_LIGHT_MAX_ON_MS
                                   ? 0
                                   : YILIAN_LIGHT_MAX_ON_MS - elapsed;
    }
    xSemaphoreGive(mutex_);
  }
#endif
  return result;
}

bool LightController::supported() const {
  return YILIAN_ENABLE_LIGHT != 0;
}

void LightController::writeOutput(uint8_t brightness) {
#if YILIAN_ENABLE_LIGHT
  const uint8_t limited_duty = static_cast<uint8_t>(
      (static_cast<uint16_t>(brightness) * YILIAN_LIGHT_MAX_BRIGHTNESS) / 100U);
  const uint8_t duty = YILIAN_LIGHT_ACTIVE_HIGH ? limited_duty
                                                 : 255 - limited_duty;
  ledcWrite(kLedcChannel, duty);
#else
  (void)brightness;
#endif
}
}  // namespace yilian
