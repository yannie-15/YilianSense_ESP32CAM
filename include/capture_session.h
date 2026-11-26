#pragma once

#include <Arduino.h>
#include <ArduinoJson.h>

#include "camera_manager.h"
#include "wifi_manager.h"

namespace yilian {

// USB configuration and the bounded local JPEG capture session. Credentials
// live only in RAM; the portable firmware does not expose an HTTP server.
class CaptureSession {
 public:
  CaptureSession(CameraManager& camera, WifiManager& wifi)
      : camera_(camera), wifi_(wifi) {}
  void begin();
  void service();

 private:
  void ready();
  void readSerial();
  void handleCommand(char* line);
  void configure(JsonDocument& request);
  void probeReceiver();
  void captureDueFrame();
  void sendPendingFrame();
  void finishFrame(bool success, int http_status, const char* code);
  void finishSession(bool stopped);
  void reset();
  void error(const char* code, int http_status = 0);
  int post(const char* path, uint8_t* body, size_t length,
           const char* content_type, uint32_t sequence = 0);

  CameraManager& camera_;
  WifiManager& wifi_;
  char serial_line_[1536]{};
  size_t serial_length_ = 0;
  bool discard_serial_line_ = false;
  char receiver_url_[80]{};
  char token_[129]{};
  bool configured_ = false;
  bool connected_reported_ = false;
  bool probe_pending_ = false;
  bool reachable_ = false;
  bool running_ = false;
  uint32_t duration_seconds_ = 3600;
  uint32_t interval_seconds_ = 240;
  uint32_t planned_ = 15;
  uint32_t sequence_ = 1;
  uint32_t succeeded_ = 0;
  uint32_t failed_ = 0;
  uint32_t started_ms_ = 0;
  camera_fb_t* pending_frame_ = nullptr;
  uint8_t send_attempts_ = 0;
  uint32_t next_send_ms_ = 0;
};
}  // namespace yilian
