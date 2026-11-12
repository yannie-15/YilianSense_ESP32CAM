# 衣联智感（YilianSense）ESP32-CAM 固件

面向校园共享洗衣场景的非侵入式视觉采集固件。项目运行于 AI-Thinker ESP32-CAM 与 OV2640 摄像头，通过局域网 HTTP 接口提供 JPEG 图像，为本地 OpenCV 图像处理、状态识别及上层应用集成提供稳定的数据入口。

本仓库聚焦设备端图像采集、网络传输、运行参数配置和异常恢复，同时提供用于链路验证的 Python 客户端。图像识别算法、业务后端和终端应用可通过公开的 HTTP API 独立接入。

## 系统架构

```text
ESP32-CAM / OV2640
        │  JPEG over HTTP
        ▼
本地边缘计算节点（Python / OpenCV）
        │  结构化识别结果
        ▼
业务服务与终端应用
```

摄像头仅负责采集和传输原始图像，计算量较大的图像预处理与识别任务由本地计算节点完成，从而兼顾嵌入式设备的资源限制与算法迭代效率。

## 主要功能

- OV2640 JPEG 图像采集，默认 VGA（640 × 480），支持 QVGA、VGA 与 SVGA 动态切换。
- 运行时检测 PSRAM；未检测到 PSRAM 时自动降级至单帧缓冲和较低分辨率。
- 2.4 GHz Wi-Fi STA 连接、断线重连、指数退避及可选 AP 调试模式。
- 单张 JPEG 抓拍和 MJPEG 实时视频流。
- 相机亮度、对比度、方向、JPEG 质量与分辨率在线配置。
- 摄像头初始化重试、连续取帧失败恢复、帧缓冲互斥及分级串口日志。
- 设备健康状态、内存、PSRAM、RSSI、抓拍耗时及错误统计查询。
- 可选补光控制模块，包含亮度限制和自动熄灭保护。
- Python/OpenCV 联调客户端，支持图像显示、保存、请求耗时与成功率统计。

## HTTP API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/capture` | 获取单张 JPEG 图像 |
| `GET` | `/stream` | 重定向至 81 端口的 MJPEG 视频流 |
| `GET` | `/health` | 查询网络、相机、内存及运行统计 |
| `GET` | `/config` | 查询当前非敏感相机配置 |
| `POST` | `/config` | 修改相机运行参数，需要 `X-API-Key` |
| `GET` | `/light` | 查询补光能力与当前状态 |
| `POST` | `/light` | 控制可选补光，需要 `X-API-Key` |

完整请求格式、响应字段、状态码和重试策略参见 [HTTP API 文档](docs/API.md)。

## 开发环境

- PlatformIO
- Arduino Framework for ESP32
- `platformio/espressif32@6.12.0`
- ArduinoJson `6.21.5`
- Python 3.10+（电脑端联调工具）

## 快速开始

### 1. 准备私有配置

复制配置模板：

```powershell
Copy-Item include\config.example.h include\yilian_config.h
```

Linux 或 macOS：

```bash
cp include/config.example.h include/yilian_config.h
```

编辑 `include/yilian_config.h`，填写 2.4 GHz Wi-Fi 信息。若需要启用相机参数写入或补光控制，应同时设置不可猜测的 API Token，并显式开启副作用接口。

`include/yilian_config.h` 已加入 `.gitignore`，不会被提交到版本库。未创建私有配置时，工程仍可使用安全默认值编译，并启动用于调试的 AP 模式。

### 2. 编译与烧录

```powershell
pio run -e esp32cam
pio run -e esp32cam -t upload --upload-port COMx
pio device monitor -b 115200 -p COMx
```

首次启动后，从串口日志获取设备 IP，并依次访问：

```text
http://设备IP/health
http://设备IP/capture
http://设备IP/stream
```

### 3. 运行电脑端联调客户端

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe scripts\capture_test.py http://设备IP
```

客户端窗口中按 `s` 保存当前图像，按 `q` 或 `Esc` 退出。长时间测试可使用 `--headless`、`--max-frames` 和 `--save-every` 等参数。

## 项目结构

```text
.
├── include/              # 配置模板、板型定义和模块接口
├── src/                  # 相机、网络、HTTP、补光和运行统计实现
├── scripts/              # Python/OpenCV 联调客户端
├── docs/                 # 部署、API、硬件与测试文档
├── platformio.ini        # 固定版本的 PlatformIO 构建配置
└── requirements.txt      # 电脑端 Python 依赖
```

## 文档

- [安装、配置、烧录与首次运行](docs/SETUP.md)
- [HTTP API 与客户端接入](docs/API.md)
- [硬件引脚、安全与隐私](docs/HARDWARE.md)
- [故障排查](docs/TROUBLESHOOTING.md)
- [测试计划与结果记录](docs/TEST_PLAN.md)

## 安全与隐私

- 图像读取接口用于可信局域网内的开发和集成，不应直接暴露到互联网。
- 参数修改和补光控制默认关闭；启用后仍需通过 `X-API-Key` 进行基本访问控制。
- 普通 HTTP 无法保护同网段内的 Token 和图像内容，正式部署应增加 TLS、受控网关或隔离网络。
- 摄像头应仅对准设备显示区域，避免采集无关人员或环境信息。
- 不得将 GPIO 直接连接大功率 LED，也不得连接或改造洗衣机内部市电与控制电路。

## 兼容性与验证状态

当前版本已通过固定 PlatformIO 工具链的完整编译，目标硬件为常见 AI-Thinker ESP32-CAM、OV2640 和 4 MB PSRAM。不同批次及克隆板可能采用不同引脚、PSRAM 或闪光灯电路，烧录前应根据实际板卡原理图进行核对。

编译成功不等同于完成真实环境验证。部署前仍应测试实际供电、摄像头排线、无线网络、安装角度、光照条件、断网恢复以及长时间连续运行稳定性。
