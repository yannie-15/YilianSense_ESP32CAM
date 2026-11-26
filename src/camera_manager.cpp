#include "camera_manager.h"

#include <ESP.h>
#include <esp_timer.h>
#include <strings.h>

#include "app_config.h"
#include "camera_config.h"
#include "log.h"
#include "runtime_metrics.h"

namespace yilian {
namespace {
constexpr char kTag[] = "camera";

uint32_t nextBackoff(uint32_t current) {
  if (current < YILIAN_CAMERA_RETRY_MIN_MS) {
    return YILIAN_CAMERA_RETRY_MIN_MS;
  }
  const uint32_t doubled = current > (YILIAN_CAMERA_RETRY_MAX_MS / 2)
                               ? YILIAN_CAMERA_RETRY_MAX_MS
                               : current * 2;
  return min(doubled, static_cast<uint32_t>(YILIAN_CAMERA_RETRY_MAX_MS));
}
}  // namespace

bool CameraManager::begin() {
  if (camera_mutex_ == nullptr) {
    camera_mutex_ = xSemaphoreCreateMutex();
  }
  if (camera_mutex_ == nullptr) {
    setLastError("camera_mutex_allocation_failed");
    YILIAN_LOGE(kTag, "无法创建相机互斥量");
    return false;
  }

  psram_available_ = psramFound();
  YILIAN_LOGI(kTag, "PSRAM: %s, total=%u, free=%u",
              psram_available_ ? "available" : "not found",
              static_cast<unsigned>(ESP.getPsramSize()),
              static_cast<unsigned>(ESP.getFreePsram()));
  if (!psram_available_) {
    YILIAN_LOGW(kTag, "未检测到 PSRAM，将降级为 QVGA/单帧缓冲/DRAM");
  }

  retry_delay_ms_ = YILIAN_CAMERA_RETRY_MIN_MS;
  for (uint8_t attempt = 1; attempt <= YILIAN_CAMERA_INIT_RETRIES; ++attempt) {
    xSemaphoreTake(camera_mutex_, portMAX_DELAY);
    const bool ok = initializeOnce();
    xSemaphoreGive(camera_mutex_);
    if (ok) {
      return true;
    }
    if (attempt < YILIAN_CAMERA_INIT_RETRIES) {
      const uint32_t wait_ms = min<uint32_t>(500UL << (attempt - 1), 2000UL);
      YILIAN_LOGW(kTag, "初始化失败，第 %u/%u 次；%u ms 后重试",
                  static_cast<unsigned>(attempt),
                  static_cast<unsigned>(YILIAN_CAMERA_INIT_RETRIES),
                  static_cast<unsigned>(wait_ms));
      delay(wait_ms);
    }
  }

  next_retry_ms_ = millis() + retry_delay_ms_;
  YILIAN_LOGE(kTag, "有限初始化重试已用完；后台将按退避策略继续恢复");
  return false;
}

bool CameraManager::initializeOnce() {
  if (driver_started_) {
    const esp_err_t deinit_result = esp_camera_deinit();
    if (deinit_result != ESP_OK) {
      YILIAN_LOGW(kTag, "相机反初始化返回 0x%04X",
                  static_cast<unsigned>(deinit_result));
    }
    driver_started_ = false;
    delay(50);
  }

  framesize_t configured_size = FRAMESIZE_VGA;
  if (!frameSizeFromName(String(YILIAN_DEFAULT_FRAME_SIZE), configured_size)) {
    YILIAN_LOGW(kTag, "默认 frame_size 无效，回退到 VGA");
    configured_size = FRAMESIZE_VGA;
  }
  if (!psram_available_) {
    configured_size = FRAMESIZE_QVGA;
  }

  camera_config_t config{};
  config.ledc_channel = LEDC_CHANNEL_0;
  config.ledc_timer = LEDC_TIMER_0;
  config.pin_d0 = camera_board::kPinY2;
  config.pin_d1 = camera_board::kPinY3;
  config.pin_d2 = camera_board::kPinY4;
  config.pin_d3 = camera_board::kPinY5;
  config.pin_d4 = camera_board::kPinY6;
  config.pin_d5 = camera_board::kPinY7;
  config.pin_d6 = camera_board::kPinY8;
  config.pin_d7 = camera_board::kPinY9;
  config.pin_xclk = camera_board::kPinXclk;
  config.pin_pclk = camera_board::kPinPclk;
  config.pin_vsync = camera_board::kPinVsync;
  config.pin_href = camera_board::kPinHref;
  config.pin_sccb_sda = camera_board::kPinSiod;
  config.pin_sccb_scl = camera_board::kPinSioc;
  config.pin_pwdn = camera_board::kPinPwdn;
  config.pin_reset = camera_board::kPinReset;
  config.xclk_freq_hz = camera_board::kXclkFrequencyHz;
  config.pixel_format = PIXFORMAT_JPEG;
  config.frame_size = configured_size;
  config.jpeg_quality = constrain(YILIAN_DEFAULT_JPEG_QUALITY, 10, 63);
  config.fb_count = psram_available_ ? 2 : 1;
  config.fb_location = psram_available_ ? CAMERA_FB_IN_PSRAM : CAMERA_FB_IN_DRAM;
  config.grab_mode = psram_available_ ? CAMERA_GRAB_LATEST
                                      : CAMERA_GRAB_WHEN_EMPTY;

  const esp_err_t result = esp_camera_init(&config);
  if (result != ESP_OK) {
    char error[96];
    snprintf(error, sizeof(error), "esp_camera_init_failed_0x%04X",
             static_cast<unsigned>(result));
    setLastError(error);
    setInitialized(false);
    YILIAN_LOGE(kTag, "esp_camera_init 失败: 0x%04X",
                static_cast<unsigned>(result));
    return false;
  }
  driver_started_ = true;

  sensor_t* sensor = esp_camera_sensor_get();
  if (sensor == nullptr) {
    setLastError("camera_sensor_not_available");
    setInitialized(false);
    esp_camera_deinit();
    driver_started_ = false;
    YILIAN_LOGE(kTag, "初始化后无法取得 sensor 句柄");
    return false;
  }

  CameraSettings desired{
      configured_size,
      constrain(YILIAN_DEFAULT_JPEG_QUALITY, 10, 63),
      constrain(YILIAN_DEFAULT_BRIGHTNESS, -2, 2),
      constrain(YILIAN_DEFAULT_CONTRAST, -2, 2),
      YILIAN_DEFAULT_HMIRROR != 0,
      YILIAN_DEFAULT_VFLIP != 0,
  };
  if (!applySettingsToSensor(sensor, desired)) {
    setLastError("camera_default_settings_failed");
    setInitialized(false);
    esp_camera_deinit();
    driver_started_ = false;
    YILIAN_LOGE(kTag, "传感器默认参数设置失败");
    return false;
  }

  portENTER_CRITICAL(&state_mux_);
  settings_ = desired;
  initialized_ = true;
  recovery_requested_ = false;
  consecutive_capture_failures_ = 0;
  last_error_[0] = '\0';
  portEXIT_CRITICAL(&state_mux_);
  retry_delay_ms_ = YILIAN_CAMERA_RETRY_MIN_MS;

  const bool is_ov2640 = sensor->id.PID == OV2640_PID;
  YILIAN_LOGI(kTag,
              "初始化成功: sensor=%s PID=0x%02X, frame=%s, quality=%d, fb_count=%u",
              is_ov2640 ? "OV2640" : "unexpected",
              static_cast<unsigned>(sensor->id.PID),
              frameSizeName(desired.frame_size), desired.jpeg_quality,
              static_cast<unsigned>(config.fb_count));
  if (!is_ov2640) {
    YILIAN_LOGW(kTag, "检测到的传感器不是目标 OV2640，请核对实际模组");
  }
  return true;
}

bool CameraManager::prepareSession() {
  if (camera_mutex_ == nullptr ||
      xSemaphoreTake(camera_mutex_, pdMS_TO_TICKS(500)) != pdTRUE) {
    setLastError("camera_startup_busy");
    return false;
  }

  // On ESP32-CAM, the initial Wi-Fi setup can leave an already initialized
  // camera pipeline unable to supply frames. Rebuild it after network setup,
  // rather than spending the first scheduled captures waiting for recovery.
  setInitialized(false);
  if (!initializeOnce()) {
    next_retry_ms_ = millis() + YILIAN_CAMERA_RETRY_MIN_MS;
    xSemaphoreGive(camera_mutex_);
    return false;
  }
  g_metrics.recordCameraReinitialization();

  bool verified = false;
  // esp_camera_fb_get has a bounded 4-second wait in the pinned driver.
  // Two attempts allow a warm-up frame to be missed without an unbounded
  // startup retry loop. Every acquired frame is returned on every path.
  for (uint8_t attempt = 0; attempt < 2; ++attempt) {
    delay(100);
    camera_fb_t* frame = esp_camera_fb_get();
    if (frame == nullptr) continue;
    const bool jpeg = frame->format == PIXFORMAT_JPEG && frame->len >= 4 &&
                      frame->buf[0] == 0xFF && frame->buf[1] == 0xD8 &&
                      frame->buf[frame->len - 2] == 0xFF &&
                      frame->buf[frame->len - 1] == 0xD9;
    esp_camera_fb_return(frame);
    if (jpeg) {
      verified = true;
      break;
    }
  }
  if (!verified) {
    requestRecovery("camera_startup_frame_failed");
  }
  xSemaphoreGive(camera_mutex_);
  return verified;
}

bool CameraManager::applySettingsToSensor(
    sensor_t* sensor, const CameraSettings& settings) const {
  if (sensor == nullptr) {
    return false;
  }
  // 不使用 && 短路：即使某个 setter 失败，也要执行其余项。这样失败后的
  // 回滚能够尽量恢复完整旧配置，而不是停在一半的新旧混合状态。
  int result = 0;
  result |= sensor->set_framesize(sensor, settings.frame_size);
  result |= sensor->set_quality(sensor, settings.jpeg_quality);
  result |= sensor->set_brightness(sensor, settings.brightness);
  result |= sensor->set_contrast(sensor, settings.contrast);
  result |= sensor->set_hmirror(sensor, settings.horizontal_mirror ? 1 : 0);
  result |= sensor->set_vflip(sensor, settings.vertical_flip ? 1 : 0);
  return result == 0;
}

void CameraManager::service() {
  bool should_retry = false;
  portENTER_CRITICAL(&state_mux_);
  should_retry = recovery_requested_ || !initialized_;
  portEXIT_CRITICAL(&state_mux_);
  if (!should_retry || static_cast<int32_t>(millis() - next_retry_ms_) < 0) {
    return;
  }
  if (xSemaphoreTake(camera_mutex_, pdMS_TO_TICKS(100)) != pdTRUE) {
    return;
  }

  YILIAN_LOGW(kTag, "执行后台相机恢复");
  const bool recovered = initializeOnce();
  xSemaphoreGive(camera_mutex_);
  if (recovered) {
    g_metrics.recordCameraReinitialization();
    YILIAN_LOGI(kTag, "相机后台恢复成功");
  } else {
    retry_delay_ms_ = nextBackoff(retry_delay_ms_);
    next_retry_ms_ = millis() + retry_delay_ms_;
    YILIAN_LOGW(kTag, "相机恢复失败，下一次重试约在 %u ms 后",
                static_cast<unsigned>(retry_delay_ms_));
  }
}

AcquiredFrame CameraManager::acquireFrame(uint32_t timeout_ms) {
  AcquiredFrame result;
  if (camera_mutex_ == nullptr ||
      xSemaphoreTake(camera_mutex_, pdMS_TO_TICKS(timeout_ms)) != pdTRUE) {
    result.status = FrameAcquireStatus::kBusy;
    g_metrics.recordCaptureBusy();
    return result;
  }

  if (!initialized()) {
    xSemaphoreGive(camera_mutex_);
    result.status = FrameAcquireStatus::kNotInitialized;
    return result;
  }

  const int64_t start_us = esp_timer_get_time();
  camera_fb_t* frame = esp_camera_fb_get();
  const uint32_t capture_ms = static_cast<uint32_t>(
      (esp_timer_get_time() - start_us + 999) / 1000);
  if (frame == nullptr) {
    g_metrics.recordCaptureFailure();
    portENTER_CRITICAL(&state_mux_);
    ++consecutive_capture_failures_;
    const bool recovery_needed = consecutive_capture_failures_ >=
                                 YILIAN_MAX_CONSECUTIVE_CAPTURE_FAILURES;
    portEXIT_CRITICAL(&state_mux_);
    xSemaphoreGive(camera_mutex_);
    result.status = FrameAcquireStatus::kCaptureFailed;
    YILIAN_LOGE(kTag, "取帧失败，连续失败=%u",
                static_cast<unsigned>(consecutive_capture_failures_));
    if (recovery_needed) {
      requestRecovery("too_many_capture_failures");
    }
    return result;
  }

  portENTER_CRITICAL(&state_mux_);
  consecutive_capture_failures_ = 0;
  portEXIT_CRITICAL(&state_mux_);
  g_metrics.recordCaptureSuccess(capture_ms, frame->len);
  result.frame = frame;
  result.status = FrameAcquireStatus::kOk;
  result.capture_ms = capture_ms;
  return result;
}

void CameraManager::releaseFrame(camera_fb_t* frame) {
  if (frame != nullptr) {
    esp_camera_fb_return(frame);
  }
  if (camera_mutex_ != nullptr) {
    xSemaphoreGive(camera_mutex_);
  }
}

bool CameraManager::updateSettings(const CameraSettingsPatch& patch,
                                   String& error) {
  if (camera_mutex_ == nullptr ||
      xSemaphoreTake(camera_mutex_,
                     pdMS_TO_TICKS(YILIAN_CAPTURE_LOCK_TIMEOUT_MS)) != pdTRUE) {
    error = "camera_busy";
    return false;
  }
  if (!initialized()) {
    xSemaphoreGive(camera_mutex_);
    error = "camera_not_initialized";
    return false;
  }

  const CameraSettings previous = settings();
  CameraSettings candidate = previous;
  if (patch.has_frame_size) candidate.frame_size = patch.frame_size;
  if (patch.has_jpeg_quality) candidate.jpeg_quality = patch.jpeg_quality;
  if (patch.has_brightness) candidate.brightness = patch.brightness;
  if (patch.has_contrast) candidate.contrast = patch.contrast;
  if (patch.has_horizontal_mirror) {
    candidate.horizontal_mirror = patch.horizontal_mirror;
  }
  if (patch.has_vertical_flip) candidate.vertical_flip = patch.vertical_flip;

  if (candidate.jpeg_quality < 10 || candidate.jpeg_quality > 63) {
    xSemaphoreGive(camera_mutex_);
    error = "jpeg_quality_must_be_10_to_63";
    return false;
  }
  if (candidate.brightness < -2 || candidate.brightness > 2 ||
      candidate.contrast < -2 || candidate.contrast > 2) {
    xSemaphoreGive(camera_mutex_);
    error = "brightness_and_contrast_must_be_-2_to_2";
    return false;
  }
  if (!psram_available_ && candidate.frame_size > FRAMESIZE_VGA) {
    xSemaphoreGive(camera_mutex_);
    error = "frame_size_above_vga_requires_psram";
    return false;
  }

  sensor_t* sensor = esp_camera_sensor_get();
  if (!applySettingsToSensor(sensor, candidate)) {
    const bool rollback_ok = applySettingsToSensor(sensor, previous);
    xSemaphoreGive(camera_mutex_);
    if (!rollback_ok) {
      error = "sensor_settings_rollback_failed";
      requestRecovery("sensor_settings_rollback_failed");
    } else {
      error = "sensor_rejected_settings";
      setLastError("sensor_rejected_runtime_settings");
    }
    return false;
  }

  portENTER_CRITICAL(&state_mux_);
  settings_ = candidate;
  portEXIT_CRITICAL(&state_mux_);
  xSemaphoreGive(camera_mutex_);
  setLastError("");
  error = "";
  YILIAN_LOGI(kTag, "配置已更新: frame=%s quality=%d brightness=%d contrast=%d",
              frameSizeName(candidate.frame_size), candidate.jpeg_quality,
              candidate.brightness, candidate.contrast);
  return true;
}

CameraSettings CameraManager::settings() const {
  portENTER_CRITICAL(&state_mux_);
  const CameraSettings copy = settings_;
  portEXIT_CRITICAL(&state_mux_);
  return copy;
}

bool CameraManager::initialized() const {
  portENTER_CRITICAL(&state_mux_);
  const bool value = initialized_;
  portEXIT_CRITICAL(&state_mux_);
  return value;
}

String CameraManager::lastError() const {
  char copy[sizeof(last_error_)];
  portENTER_CRITICAL(&state_mux_);
  strlcpy(copy, last_error_, sizeof(copy));
  portEXIT_CRITICAL(&state_mux_);
  return String(copy);
}

void CameraManager::requestRecovery(const char* reason) {
  portENTER_CRITICAL(&state_mux_);
  recovery_requested_ = true;
  initialized_ = false;
  strlcpy(last_error_, reason, sizeof(last_error_));
  portEXIT_CRITICAL(&state_mux_);
  next_retry_ms_ = millis() + YILIAN_CAMERA_RETRY_MIN_MS;
  YILIAN_LOGW(kTag, "已请求相机恢复: %s", reason);
}

void CameraManager::setInitialized(bool initialized) {
  portENTER_CRITICAL(&state_mux_);
  initialized_ = initialized;
  portEXIT_CRITICAL(&state_mux_);
}

void CameraManager::setLastError(const char* error) {
  portENTER_CRITICAL(&state_mux_);
  strlcpy(last_error_, error, sizeof(last_error_));
  portEXIT_CRITICAL(&state_mux_);
}

bool CameraManager::frameSizeFromName(const String& name, framesize_t& result) {
  if (name.equalsIgnoreCase("QVGA")) {
    result = FRAMESIZE_QVGA;
  } else if (name.equalsIgnoreCase("VGA")) {
    result = FRAMESIZE_VGA;
  } else if (name.equalsIgnoreCase("SVGA")) {
    result = FRAMESIZE_SVGA;
  } else {
    return false;
  }
  return true;
}

const char* CameraManager::frameSizeName(framesize_t size) {
  switch (size) {
    case FRAMESIZE_QVGA:
      return "QVGA";
    case FRAMESIZE_VGA:
      return "VGA";
    case FRAMESIZE_SVGA:
      return "SVGA";
    default:
      return "UNKNOWN";
  }
}
}  // namespace yilian
