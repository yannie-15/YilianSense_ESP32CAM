#pragma once

#include <Arduino.h>
#include <esp_camera.h>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>

namespace yilian {

struct CameraSettings {
  framesize_t frame_size;
  int jpeg_quality;
  int brightness;
  int contrast;
  bool horizontal_mirror;
  bool vertical_flip;
};

struct CameraSettingsPatch {
  bool has_frame_size = false;
  framesize_t frame_size = FRAMESIZE_VGA;
  bool has_jpeg_quality = false;
  int jpeg_quality = 12;
  bool has_brightness = false;
  int brightness = 0;
  bool has_contrast = false;
  int contrast = 0;
  bool has_horizontal_mirror = false;
  bool horizontal_mirror = false;
  bool has_vertical_flip = false;
  bool vertical_flip = false;
};

enum class FrameAcquireStatus {
  kOk,
  kNotInitialized,
  kBusy,
  kCaptureFailed,
};

struct AcquiredFrame {
  camera_fb_t* frame = nullptr;
  FrameAcquireStatus status = FrameAcquireStatus::kNotInitialized;
  uint32_t capture_ms = 0;
};

class CameraManager {
 public:
  bool begin();
  void service();
  // Restart the capture pipeline after Wi-Fi setup, and verify a real JPEG
  // before a timed session starts. Probe frames are returned, never uploaded.
  bool prepareSession();

  AcquiredFrame acquireFrame(uint32_t timeout_ms);
  void releaseFrame(camera_fb_t* frame);

  bool updateSettings(const CameraSettingsPatch& patch, String& error);
  CameraSettings settings() const;
  bool initialized() const;
  bool psramAvailable() const { return psram_available_; }
  String lastError() const;

  static bool frameSizeFromName(const String& name, framesize_t& result);
  static const char* frameSizeName(framesize_t size);

 private:
  bool initializeOnce();
  bool applySettingsToSensor(sensor_t* sensor,
                             const CameraSettings& settings) const;
  void requestRecovery(const char* reason);
  void setInitialized(bool initialized);
  void setLastError(const char* error);

  SemaphoreHandle_t camera_mutex_ = nullptr;
  mutable portMUX_TYPE state_mux_ = portMUX_INITIALIZER_UNLOCKED;
  CameraSettings settings_{FRAMESIZE_VGA, 12, 0, 0, false, false};
  bool initialized_ = false;
  bool driver_started_ = false;
  bool psram_available_ = false;
  bool recovery_requested_ = false;
  uint32_t consecutive_capture_failures_ = 0;
  uint32_t next_retry_ms_ = 0;
  uint32_t retry_delay_ms_ = 0;
  char last_error_[96] = "not_initialized";
};
}  // namespace yilian

