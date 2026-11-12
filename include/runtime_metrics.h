#pragma once

#include <Arduino.h>

namespace yilian {

struct MetricsSnapshot {
  uint32_t capture_attempts;
  uint32_t capture_successes;
  uint32_t capture_failures;
  uint32_t capture_busy;
  uint64_t capture_bytes;
  uint32_t capture_total_ms;
  uint32_t first_capture_at_ms;
  uint32_t last_capture_at_ms;
  uint32_t last_capture_ms;
  uint32_t last_jpeg_bytes;
  uint32_t http_capture_successes;
  uint32_t http_capture_failures;
  uint32_t stream_frames;
  uint32_t stream_send_failures;
  uint32_t wifi_disconnects;
  uint32_t wifi_reconnects;
  uint32_t camera_reinitializations;
};

class RuntimeMetrics {
 public:
  void recordCaptureSuccess(uint32_t duration_ms, size_t bytes);
  void recordCaptureFailure();
  void recordCaptureBusy();
  void recordHttpCapture(bool success);
  void recordStreamFrame(bool success);
  void recordWifiDisconnect();
  void recordWifiReconnect();
  void recordCameraReinitialization();
  MetricsSnapshot snapshot() const;

 private:
  mutable portMUX_TYPE mux_ = portMUX_INITIALIZER_UNLOCKED;
  MetricsSnapshot data_{};
};

extern RuntimeMetrics g_metrics;
}  // namespace yilian

