#pragma once

#include <Arduino.h>
#include <WiFi.h>

namespace yilian {

class WifiManager {
 public:
  void begin();
  bool configure(const char* ssid, const char* password);
  void clear();
  void service();

  bool staConnected() const;
  bool apActive() const { return false; }
  IPAddress activeIp() const;
  int32_t rssi() const;
  const char* modeName() const;

 private:
  void startStaAttempt();
  uint32_t nextBackoff(uint32_t current) const;

  bool sta_attempt_active_ = false;
  bool sta_was_connected_ = false;
  bool ever_connected_ = false;
  char ssid_[33]{};
  char password_[64]{};
  uint32_t attempt_started_ms_ = 0;
  uint32_t next_attempt_ms_ = 0;
  uint32_t retry_delay_ms_ = 0;
};
}  // namespace yilian

