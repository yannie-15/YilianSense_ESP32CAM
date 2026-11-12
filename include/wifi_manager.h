#pragma once

#include <Arduino.h>
#include <WiFi.h>

namespace yilian {

class WifiManager {
 public:
  void begin();
  void service();

  bool staConnected() const;
  bool apActive() const { return ap_active_; }
  IPAddress activeIp() const;
  int32_t rssi() const;
  const char* modeName() const;

 private:
  void startStaAttempt();
  bool startFallbackAp();
  void stopFallbackAp();
  uint32_t nextBackoff(uint32_t current) const;

  bool sta_attempt_active_ = false;
  bool sta_was_connected_ = false;
  bool ever_connected_ = false;
  bool ap_active_ = false;
  uint32_t attempt_started_ms_ = 0;
  uint32_t next_attempt_ms_ = 0;
  uint32_t retry_delay_ms_ = 0;
};
}  // namespace yilian

