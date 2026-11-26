# 协作者部署

1. 获取仓库权限，按README Clone发布候选分支 `codex/release-v0.1.0-portable` 后进入根目录；主分支尚未合并本轮改动。路径可包含中文或空格；程序按 `run.py` 所在目录定位文件，不依赖运行者电脑路径。
2. 安装 Python 3.10–3.13（推荐 3.12，含 pip/venv）和对应 USB 转串口驱动。Linux 缺少 venv 时由系统包管理器安装 `python3-venv`；串口权限通常需要 dialout 组，重新登录生效。
3. 手机开启 2.4GHz 热点/兼容模式，让电脑连接热点，确保热点允许客户端间通信。
4. 用 USB 数据线和下载底板连接 ESP32-CAM，确保供电稳定。普通 UART 的 TX/RX 交叉连接、GND 共地、逻辑电平为3.3V。首次烧录前 IO0 接 GND 并复位；自动下载底板通常无需手工处理。
5. 执行 `python run.py`。首次依赖自动装入 `.venv/`，PlatformIO 工具链自动装入 `.platformio/`。网络下载失败会明确报错；修复网络后重试，不会向全局 Python 安装依赖。
6. 多串口/多网卡时选择实际下载底板和连接热点的网卡。随后自动编译、烧录。若自动下载失败，脚本确认构建成功后提示按住BOOT/IO0、按RST、等待1秒再松开BOOT，按Enter使用ROM下载。烧录后松开BOOT/断开IO0-GND并按RST；脚本等候设备握手45秒。来不及操作可用 `python run.py --skip-upload` 重试。
7. 在本地终端输入热点名称和隐藏密码。不能用重定向、管道或命令行传密码。手机密码不需要发送到聊天或修改配置文件。
8. 允许当前可信热点网卡上的 Python 入站连接。设备先执行 `/hello` 联通性预检，通过后才开始计时。默认第4分钟收到首张，第60分钟收到第15张。
9. 保持电脑唤醒、USB连接、终端开启及手机热点可用。完成后检查 `captures/reports/` 的报告和实际 JPEG；只有通过一小时实测才能勾选硬件验收项。

本版本从运行时串口配置网络，不使用校园网认证，也不依赖任何本地私有配置头文件。旧实验固件曾可能持久化过配对资料；新固件不会读取旧配对，重新烧录也不等于擦除旧 Flash 中的所有历史内容。

可复核固定平台配置的 [PlatformIO 官方说明](https://docs.platformio.org/en/latest/platforms/espressif32.html) 和串口枚举方式的 [pySerial 官方说明](https://pyserial.readthedocs.io/en/latest/tools.html#serial.tools.list_ports)。
