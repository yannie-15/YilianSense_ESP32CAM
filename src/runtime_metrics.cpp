#include "runtime_metrics.h"

#include <algorithm>

namespace yilian {
RuntimeMetrics g_metrics;

namespace {
uint32_t saturatingAdd(uint32_t current, size_t increment) {
  const uint64_t sum = static_cast<uint64_t>(current) + increment;
  return sum > UINT32_MAX ? UINT32_MAX : static_cast<uint32_t>(sum);
}

uint64_t saturatingAdd64(uint64_t current, size_t increment) {
  const uint64_t value = static_cast<uint64_t>(increment);
  return current > UINT64_MAX - value ? UINT64_MAX : current + value;
}
}  // namespace

void RuntimeMetrics::recordCaptureSuccess(uint32_t duration_ms, size_t bytes) {
  portENTER_CRITICAL(&mux_);
  ++data_.capture_attempts;
  ++data_.capture_successes;
  data_.capture_bytes = saturatingAdd64(data_.capture_bytes, bytes);
  data_.capture_total_ms =
      saturatingAdd(data_.capture_total_ms, duration_ms);
  const uint32_t now = millis();
  if (data_.capture_successes == 1) {
    data_.first_capture_at_ms = now;
  }
  data_.last_capture_at_ms = now;
  data_.last_capture_ms = duration_ms;
  data_.last_jpeg_bytes = static_cast<uint32_t>(bytes);
  portEXIT_CRITICAL(&mux_);
}

void RuntimeMetrics::recordCaptureFailure() {
  portENTER_CRITICAL(&mux_);
  ++data_.capture_attempts;
  ++data_.capture_failures;
  portEXIT_CRITICAL(&mux_);
}

void RuntimeMetrics::recordCaptureBusy() {
  portENTER_CRITICAL(&mux_);
  ++data_.capture_busy;
  portEXIT_CRITICAL(&mux_);
}

void RuntimeMetrics::recordHttpCapture(bool success) {
  portENTER_CRITICAL(&mux_);
  success ? ++data_.http_capture_successes : ++data_.http_capture_failures;
  portEXIT_CRITICAL(&mux_);
}

void RuntimeMetrics::recordStreamFrame(bool success) {
  portENTER_CRITICAL(&mux_);
  success ? ++data_.stream_frames : ++data_.stream_send_failures;
  portEXIT_CRITICAL(&mux_);
}

void RuntimeMetrics::recordWifiDisconnect() {
  portENTER_CRITICAL(&mux_);
  ++data_.wifi_disconnects;
  portEXIT_CRITICAL(&mux_);
}

void RuntimeMetrics::recordWifiReconnect() {
  portENTER_CRITICAL(&mux_);
  ++data_.wifi_reconnects;
  portEXIT_CRITICAL(&mux_);
}

void RuntimeMetrics::recordCameraReinitialization() {
  portENTER_CRITICAL(&mux_);
  ++data_.camera_reinitializations;
  portEXIT_CRITICAL(&mux_);
}

MetricsSnapshot RuntimeMetrics::snapshot() const {
  portENTER_CRITICAL(&mux_);
  const MetricsSnapshot copy = data_;
  portEXIT_CRITICAL(&mux_);
  return copy;
}
}  // namespace yilian
