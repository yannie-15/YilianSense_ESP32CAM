#include <Arduino.h>

#include "camera_manager.h"
#include "capture_session.h"
#include "light_controller.h"
#include "wifi_manager.h"

namespace {
yilian::CameraManager camera;
yilian::WifiManager wifi;
yilian::LightController light;
yilian::CaptureSession session(camera, wifi);
}  // namespace

void setup() {
  Serial.begin(115200);
  Serial.setDebugOutput(false);
  delay(300);
  light.begin();
  wifi.begin();
  camera.begin();
  session.begin();
}

void loop() {
  wifi.service();
  camera.service();
  light.service();
  session.service();
  delay(10);
}
