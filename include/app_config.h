#pragma once

// 使用项目唯一文件名，避免与 Arduino/ESP-IDF 内部的 config.h 冲突。
// 私有配置优先；没有 yilian_config.h 时使用可安全编译的模板默认值。
#if __has_include("yilian_config.h")
#include "yilian_config.h"
#define YILIAN_USING_PRIVATE_CONFIG 1
#else
#include "config.example.h"
#define YILIAN_USING_PRIVATE_CONFIG 0
#pragma message("YilianSense: include/yilian_config.h not found; using safe development defaults")
#endif

#ifndef YILIAN_FIRMWARE_VERSION
#define YILIAN_FIRMWARE_VERSION "0.1.0"
#endif

#ifndef YILIAN_DEVICE_PREFIX
#define YILIAN_DEVICE_PREFIX "yilian-cam"
#endif

#ifndef YILIAN_CAMERA_INIT_RETRIES
#define YILIAN_CAMERA_INIT_RETRIES 3
#endif

#ifndef YILIAN_CAMERA_RETRY_MIN_MS
#define YILIAN_CAMERA_RETRY_MIN_MS 5000UL
#endif

#ifndef YILIAN_CAMERA_RETRY_MAX_MS
#define YILIAN_CAMERA_RETRY_MAX_MS 60000UL
#endif

#ifndef YILIAN_CAPTURE_LOCK_TIMEOUT_MS
#define YILIAN_CAPTURE_LOCK_TIMEOUT_MS 2000UL
#endif

#ifndef YILIAN_MAX_CONSECUTIVE_CAPTURE_FAILURES
#define YILIAN_MAX_CONSECUTIVE_CAPTURE_FAILURES 5
#endif

#ifndef YILIAN_STREAM_FRAME_DELAY_MS
#define YILIAN_STREAM_FRAME_DELAY_MS 20UL
#endif

#ifndef YILIAN_MAX_POST_BODY_BYTES
#define YILIAN_MAX_POST_BODY_BYTES 512
#endif

