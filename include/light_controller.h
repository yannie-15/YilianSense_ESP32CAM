#pragma once

#include <Arduino.h>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>

namespace yilian {

struct LightState {
  bool supported;
  bool enabled;
  uint8_t brightness;
  uint8_t max_brightness;
  uint32_t remaining_on_ms;
};

class LightController {
 public:
  void begin();
  void service();
  bool set(bool enabled, int brightness, String& error);
  LightState state() const;
  bool supported() const;

 private:
  void writeOutput(uint8_t brightness);

  mutable SemaphoreHandle_t mutex_ = nullptr;
  bool enabled_ = false;
  uint8_t brightness_ = 0;
  uint32_t enabled_at_ms_ = 0;
};
}  // namespace yilian

