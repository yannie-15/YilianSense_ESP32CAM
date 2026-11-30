#pragma once

#include <Arduino.h>
#include <ArduinoJson.h>

#include "camera_manager.h"
#include "wifi_manager.h"

namespace yilian {

// USB configuration and the bounded local JPEG capture session.
//
// Credentials and the capture plan are persisted in NVS so the board can run
// standalone: after it is unplugged from the PC and powered from an external
// 5V supply, it reconnects to the hotspot and resumes the same session on its
// own. The host only needs to keep its HTTP receiver running.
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
  bool startSession();
  void probeReceiver();
  void captureDueFrame();
  void sendPendingFrame();
  void finishFrame(bool success, int http_status, const char* code);
  void finishSession(bool stopped);
  void reset();
  void error(const char* code, int http_status = 0);
  int post(const char* path, uint8_t* body, size_t length,
           const char* content_type, uint32_t sequence = 0);

  void loadPersistedConfig();
  void persistConfig(const char* ssid, const char* password);
  void clearPersistedConfig();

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
  // Set when the plan was restored from NVS at boot: capture starts by itself
  // as soon as the receiver probe succeeds, with no USB command required.
  bool autostart_pending_ = false;
  uint32_t duration_seconds_ = 3600;
  uint32_t interval_seconds_ = 20;
  uint32_t planned_ = 180;
  uint32_t sequence_ = 1;
  uint32_t succeeded_ = 0;
  uint32_t failed_ = 0;
  uint32_t started_ms_ = 0;
  camera_fb_t* pending_frame_ = nullptr;
  uint8_t send_attempts_ = 0;
  uint32_t next_send_ms_ = 0;
  // Retry cadence for the boot-restored plan while the host receiver is not
  // reachable yet (for example the PC is still starting up).
  uint32_t next_probe_ms_ = 0;
};
}  // namespace yilian
