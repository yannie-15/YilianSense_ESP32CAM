# 衣联智感 ESP32-CAM 固件

角色 A 的可烧录固件：AI-Thinker ESP32-CAM + OV2640 负责采集 JPEG，经局域网 HTTP 提供给电脑端 OpenCV。OCR、后端、数据库和微信小程序不在本仓库范围内。

> 当前版本已按常见 AI-Thinker 引脚实现，但尚未在你的实物板、摄像头排线、PSRAM 和网络环境上验证。任务中提到的《衣联智感_方案设计报告(1).docx》、小组分工与 DDL 截图没有出现在工作区，本版仅以已粘贴的任务说明为依据。

## 已实现接口

- `GET /capture`：单张 JPEG。
- `GET /stream`：从 80 端口重定向到 `http://设备IP:81/stream` 的 MJPEG 流；分离端口可防止长连接阻塞控制接口。
- `GET /health`：联网、相机、内存、PSRAM、运行时间和抓拍统计。
- `GET /config`：非敏感相机配置。
- `POST /config`：带 `X-API-Key` 的参数调整。
- `GET /light`：查询补光能力与当前状态；`POST /light` 使用 `X-API-Key` 控制可选补光，未编译启用时明确返回不支持。
- STA 自动重连，并可回退到开发用 AP。
- 摄像头有限重试、抓帧互斥、错误统计和串口分级日志。
- `scripts/capture_test.py`：电脑端抓取、显示、保存、耗时与成功率统计，不含 OCR。

## 五分钟上手

1. 安装 VS Code 的 PlatformIO IDE 扩展，打开本目录。
2. 复制配置模板：

   ```powershell
   Copy-Item include\config.example.h include\yilian_config.h
   ```

3. 在私有的 `include/yilian_config.h` 中填写 2.4 GHz Wi-Fi；如要启用配置/灯光写操作，同时换成随机 API token 并显式允许副作用接口。该文件已被 Git 忽略。
4. 在 PlatformIO 中执行 **Build**，连接 ESP32-CAM-MB 后执行 **Upload**，再以 115200 baud 打开 **Monitor**。
5. 从串口复制设备 IP，浏览器打开 `http://设备IP/health` 和 `http://设备IP/capture`。
6. 电脑端联调：

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   .\.venv\Scripts\python.exe scripts\capture_test.py http://设备IP
   ```

没有路由器或校园网认证不兼容时，使用手机 2.4 GHz 热点；若启用了 AP 回退，也可连接设备 AP 后访问 `http://192.168.4.1/health`。不要把调试 HTTP 服务做公网端口映射。

## 文档

- [安装、配置、烧录与首次运行](docs/SETUP.md)
- [给同学 B 的 HTTP API 说明](docs/API.md)
- [硬件引脚、安全与隐私](docs/HARDWARE.md)
- [故障排查](docs/TROUBLESHOOTING.md)
- [三周测试计划与结果记录](docs/TEST_PLAN.md)

## 边界与已知限制

- `/capture` 和图像流默认只依赖可信局域网边界，读取接口没有强认证；正式部署前必须增加完整认证/TLS 或放在受控网关后。
- 副作用接口默认关闭；启用后仍必须携带 `X-API-Key`。HTTP token 在同一局域网中是明文，不能替代 TLS。
- 流服务限制并发以保护 ESP32 内存；图像参数修改与抓帧使用互斥，繁忙时客户端应退避重试。
- ESP32 只负责原图采集与断网重连，不缓存电脑端识别结果。断电期间不能采集，恢复供电后会重新初始化并联网。
- 编译通过不代表真实洗衣房光照、角度、网络和长时间运行已经验证；不得凭空填写性能值。

