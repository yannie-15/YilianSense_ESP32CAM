# HTTP API（供角色 B 联调）

控制服务默认在 80 端口，MJPEG 服务默认在 81 端口。以下示例假设设备 IP 为 `192.168.1.42`。所有 JSON 响应均使用 UTF-8；设备资源有限，请不要无间隔并发轮询。

## 快速调用

```python
import cv2
import numpy as np
import requests

r = requests.get("http://192.168.1.42/capture", timeout=(3, 8))
r.raise_for_status()
image = cv2.imdecode(np.frombuffer(r.content, np.uint8), cv2.IMREAD_COLOR)
if image is None:
    raise RuntimeError("JPEG 解码失败")
```

完整的重试、显示、保存和统计客户端见 `scripts/capture_test.py`。

## GET /capture

获取一张最新 JPEG。

成功响应：

- 状态：`200 OK`
- `Content-Type: image/jpeg`
- `Content-Length`：实际 JPEG 字节数
- Body：JPEG 二进制，不是 Base64，也不是 JSON

```powershell
curl.exe --fail --output capture.jpg http://192.168.1.42/capture
```

客户端一次只发一个抓拍请求。设备繁忙或内存不足时应等待再试，不要立即高频重放。

## GET /stream

访问 `http://192.168.1.42/stream` 会重定向到 `http://192.168.1.42:81/stream`。实际响应为：

```text
Content-Type: multipart/x-mixed-replace; boundary=frame
```

每一部分是 JPEG。浏览器可直接打开；程序端推荐使用 81 端口的最终 URL，避免某些 MJPEG 客户端不跟随重定向。流客户端断开后设备会释放当前帧。为保护内存，固件可能只允许一个流连接；需要单张算法输入时优先使用 `/capture`。

## GET /health

返回运行状态。至少包含：

```json
{
  "device_id": "yilian-cam-a1b2c3d4e5f6",
  "firmware_version": "0.1.0",
  "uptime_ms": 123456,
  "wifi_connected": true,
  "ip": "192.168.1.42",
  "wifi_rssi": -55,
  "psram_available": true,
  "free_heap": 142000,
  "camera_initialized": true
}
```

固件还返回 `network_mode`、最小空闲堆、PSRAM 大小、最近/平均取帧耗时、观测取帧率、累计字节、成功/失败次数和 `stream_client_active`。字段可能向后兼容地增加，客户端不要因出现未知字段而失败。`wifi_connected` 只表示 STA 是否连接；AP 模式下它为 `false`，但 `network_mode` 为 `AP` 且 `ip` 通常有效。非 STA 状态的 `wifi_rssi` 为 `null`。

## GET /config

返回当前非敏感配置，不返回 Wi-Fi 密码或 API token：

```json
{
  "frame_size": "VGA",
  "jpeg_quality": 12,
  "brightness": 0,
  "contrast": 0,
  "horizontal_mirror": false,
  "vertical_flip": false
}
```

支持的 `frame_size` 以设备响应和当前传感器能力为准；检测到 PSRAM 时第一版返回 `QVGA`、`VGA`、`SVGA`，无 PSRAM 时为保护内存不提供 `SVGA`。JPEG quality 数值越小画质越高、数据通常越大。

## POST /config

局部修改相机参数。请求必须为 JSON，携带私有配置中的 token：

```powershell
curl.exe -X POST http://192.168.1.42/config `
  -H "Content-Type: application/json" `
  -H "X-API-Key: 请替换" `
  -d '{"frame_size":"QVGA","jpeg_quality":14,"brightness":1}'
```

可选字段与范围：

| 字段 | 类型 | 合法值 |
| --- | --- | --- |
| `frame_size` | string | `QVGA`、`VGA`、`SVGA`（以固件支持为准） |
| `jpeg_quality` | integer | 10–63；越小画质越高 |
| `brightness` | integer | -2–2 |
| `contrast` | integer | -2–2 |
| `horizontal_mirror` | boolean | `true` / `false` |
| `vertical_flip` | boolean | `true` / `false` |

JSON 语法错误、空对象或未知字段返回 `400`，请求体过大返回 `413`，字段类型或取值范围错误返回 `422`；这些情况不会写入传感器。参数在重启后恢复编译配置；第一版不写 Flash，避免频繁磨损。

## GET /light 与 POST /light

`GET /light` 不产生副作用，返回：

```json
{
  "supported": false,
  "enabled": false,
  "brightness": 0,
  "max_brightness": 100,
  "remaining_on_ms": 0,
  "gpio": -1
}
```

`brightness` 是 0–100% 的软件控制量；启用灯光的构建会把它映射到私有配置规定的安全 PWM 上限。`remaining_on_ms` 是自动熄灭前剩余时间；不支持灯光时 `gpio` 为 `-1`。

`POST /light` 控制可选补光：

```powershell
curl.exe -X POST http://192.168.1.42/light `
  -H "Content-Type: application/json" `
  -H "X-API-Key: 请替换" `
  -d '{"enabled":true,"brightness":40}'
```

- `enabled`：必填 boolean。
- `brightness`：可选整数百分比；启用时为 1–100，关闭时可为 0。省略时沿用当前值；首次启用应明确传入非零值。
- 未编译启用灯光时返回 `501 Not Implemented`。
- 不要让板载闪光 LED 长期高亮；外接 5 V 大功率 LED 不能由 GPIO 直接驱动。

## 访问控制

`POST /config` 和 `POST /light` 只有在私有配置显式允许副作用接口后才开放，并要求 `X-API-Key`。缺失/错误 token 返回 `401`，编译配置未开放时返回 `403`。token 通过普通 HTTP 明文传输，因此仅适合可信隔离局域网；公网或正式部署需要 TLS/网关认证。

读取接口为组内快速联调默认不鉴权。请将设备和电脑放在可信局域网，不做公网映射，不在不可信校园共享网直接暴露。

## 错误与重试

常见状态码：

| 状态 | 含义 | 客户端建议 |
| --- | --- | --- |
| 400 | JSON 语法、空请求或未知字段错误 | 修正请求，不自动重复同一错误请求 |
| 401 | API token 缺失或错误 | 检查 `X-API-Key` |
| 403 | 副作用接口未启用 | 修改私有编译配置并重新烧录 |
| 413 | 请求体超过固件上限 | 缩小 JSON 请求 |
| 422 | 字段类型或取值范围非法 | 按接口范围修正请求 |
| 404 | 路径不存在 | 检查端口与路径 |
| 429 | 相机/流连接繁忙 | 0.5、1、2、4 s 指数退避 |
| 500 | 取帧或传感器操作失败 | 退避重试，同时查看 `/health` 和串口 |
| 503 | 相机未初始化或服务暂不可用 | 2–10 s 退避；持续发生则人工检查 |
| 501 | 当前硬件/编译未支持灯光 | 不再重试，检查配置与接线 |

推荐连接超时 3 s、读取超时 8 s；失败后采用有上限的指数退避并加入少量随机抖动。不要把一次失败视为 OCR 结果，也不要并发多个抓拍循环。Python `requests` 默认跟随 30x 重定向，但某些视频库不会。

## 性能口径

- 摄像头取帧时间：设备从 `esp_camera_fb_get()` 开始到获得 JPEG 的时间；`average_capture_ms` 是成功帧平均值。
- `observed_capture_fps`：首次至最近一次成功取帧之间的观测速率，包含请求间隔，需结合测试负载解释。
- HTTP 请求耗时：电脑发请求到完整接收 JPEG；客户端会输出。
- 电脑端完整链路帧率：请求、接收、JPEG 解码、显示/保存的整体成功帧数除以时间。

三者不可互相替代。请同时记录 JPEG 字节数、RSSI、成功率与空闲内存；不得用浏览器看起来“流畅”代替量化结果。

