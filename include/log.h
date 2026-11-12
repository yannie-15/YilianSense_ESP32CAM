#pragma once

#include <Arduino.h>

#define YILIAN_LOGE(tag, fmt, ...) \
  Serial.printf("[%10lu] [E] [%s] " fmt "\n", millis(), tag, ##__VA_ARGS__)
#define YILIAN_LOGW(tag, fmt, ...) \
  Serial.printf("[%10lu] [W] [%s] " fmt "\n", millis(), tag, ##__VA_ARGS__)
#define YILIAN_LOGI(tag, fmt, ...) \
  Serial.printf("[%10lu] [I] [%s] " fmt "\n", millis(), tag, ##__VA_ARGS__)
#define YILIAN_LOGD(tag, fmt, ...) \
  Serial.printf("[%10lu] [D] [%s] " fmt "\n", millis(), tag, ##__VA_ARGS__)

