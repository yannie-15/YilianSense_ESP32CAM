#pragma once

// 复制为 include/yilian_config.h 后再填写。私有文件已被 .gitignore 忽略。
// 留空 SSID 时固件不会尝试 STA，而会直接启动开发用 AP。
#define YILIAN_WIFI_SSID ""
#define YILIAN_WIFI_PASSWORD ""

// STA 连接失败时启动临时 AP。校园网网页认证通常不适用于 ESP32。
#define YILIAN_ENABLE_AP_FALLBACK 1
#define YILIAN_AP_SSID "YilianSense-Setup"
#define YILIAN_AP_PASSWORD "yilian123"
#define YILIAN_KEEP_AP_WHEN_STA_CONNECTED 0

// 副作用接口默认关闭。启用时请使用至少 12 字符、不可提交到 Git 的随机令牌。
#define YILIAN_ALLOW_MUTATIONS 0
#define YILIAN_API_TOKEN ""

// AI-Thinker 常见板载白色闪光 LED 为 GPIO4，高电平点亮。
// 默认禁用，避免克隆板引脚差异、SD 卡冲突及意外长亮。
#define YILIAN_ENABLE_LIGHT 0
#define YILIAN_LIGHT_GPIO 4
#define YILIAN_LIGHT_ACTIVE_HIGH 1
// HTTP API 使用 0~100%；此值是映射后的底层 8-bit PWM duty 安全上限。
#define YILIAN_LIGHT_MAX_BRIGHTNESS 64
#define YILIAN_LIGHT_MAX_ON_MS 30000UL

// 网络与恢复参数。
#define YILIAN_HTTP_PORT 80
#define YILIAN_STREAM_PORT 81
#define YILIAN_WIFI_CONNECT_TIMEOUT_MS 15000UL
#define YILIAN_WIFI_RETRY_MIN_MS 5000UL
#define YILIAN_WIFI_RETRY_MAX_MS 60000UL

// 相机默认参数。quality 越小，JPEG 质量越高、数据也通常越大。
#define YILIAN_DEFAULT_FRAME_SIZE "VGA"
#define YILIAN_DEFAULT_JPEG_QUALITY 12
#define YILIAN_DEFAULT_BRIGHTNESS 0
#define YILIAN_DEFAULT_CONTRAST 0
#define YILIAN_DEFAULT_HMIRROR 0
#define YILIAN_DEFAULT_VFLIP 0

