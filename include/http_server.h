#pragma once

#include <Arduino.h>
#include <esp_http_server.h>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>

#include "camera_manager.h"
#include "light_controller.h"
#include "wifi_manager.h"

namespace yilian {

class HttpServer {
 public:
  HttpServer(CameraManager& camera, WifiManager& wifi, LightController& light)
      : camera_(camera), wifi_(wifi), light_(light) {}

  bool begin();
  void stop();

 private:
  using Handler = esp_err_t (*)(httpd_req_t*);

  bool registerHandler(httpd_handle_t server, const char* uri,
                       httpd_method_t method, Handler handler);
  bool receiveBody(httpd_req_t* req, char* buffer, size_t capacity,
                   String& error) const;
  bool authorizeMutation(httpd_req_t* req);
  esp_err_t sendJsonError(httpd_req_t* req, const char* status,
                          const char* code, const char* message,
                          const char* retry_after = nullptr) const;
  esp_err_t sendConfigResponse(httpd_req_t* req) const;
  esp_err_t sendLightResponse(httpd_req_t* req) const;

  static HttpServer* self(httpd_req_t* req);
  static esp_err_t handleIndex(httpd_req_t* req);
  static esp_err_t handleCapture(httpd_req_t* req);
  static esp_err_t handleStreamRedirect(httpd_req_t* req);
  static esp_err_t handleStream(httpd_req_t* req);
  static esp_err_t handleHealth(httpd_req_t* req);
  static esp_err_t handleGetConfig(httpd_req_t* req);
  static esp_err_t handlePostConfig(httpd_req_t* req);
  static esp_err_t handleGetLight(httpd_req_t* req);
  static esp_err_t handlePostLight(httpd_req_t* req);
  static esp_err_t handleNotFound(httpd_req_t* req, httpd_err_code_t error);

  CameraManager& camera_;
  WifiManager& wifi_;
  LightController& light_;
  httpd_handle_t control_server_ = nullptr;
  httpd_handle_t stream_server_ = nullptr;
  SemaphoreHandle_t stream_slot_ = nullptr;
  volatile bool stream_active_ = false;
};
}  // namespace yilian

