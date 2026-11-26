# YilianSense ESP32-CAM v0.1.0 — Portable Local Capture

使用 **手机 2.4 GHz 热点**，将 AI-Thinker ESP32-CAM / OV2640 拍摄的 JPEG 保存到同一热点下的电脑。默认连续运行 **60 分钟，每 4 分钟一张，共 15 张**。仅做本地采集，不使用校园网账号、云服务、视频编码或视觉识别。

当前为发布候选版；实际验证情况见 [发布审计](docs/RELEASE_READINESS.md)。编译、模拟测试与真实一小时采集分别记录。

## 三步启动

```bash
git clone --branch codex/release-v0.1.0-portable https://github.com/yannie-15/YilianSense_ESP32CAM.git
cd YilianSense_ESP32CAM
python run.py
```

当前使用发布候选分支 `codex/release-v0.1.0-portable`，主分支尚未合并本轮改动。私有仓库需要先获得 GitHub 访问权限。如果系统使用 `python3` 命令，请将上述 `python` 换为 `python3`。

首次准备：

- 安装 Python **3.10–3.13**（推荐 3.12，含 pip 和 venv）及 Git，允许联网下载依赖和 PlatformIO 工具链。
- 手机开启 **2.4 GHz / 兼容模式**热点，电脑连接此热点；关闭会隔离客户端的设置。
- ESP32-CAM 通过 USB 下载底板或 USB-UART 和**数据线**接电脑，安装对应串口驱动。使用稳定 5V 电源，串口逻辑电平为 3.3V。详见 [硬件说明](docs/HARDWARE.md)。
- 首次烧录会替换板上程序。支持自动下载的底板自动处理；普通 USB-UART 需要 IO0 接 GND 后复位进入下载模式，烧录后断开 IO0-GND 并复位。脚本不会自动接线。

脚本自动建立 `.venv/`、安装固定版本依赖、识别 USB 串口和本机局域网地址、编译及烧录固件，再提示输入热点名称和隐藏密码。存在多个 USB 串口或网络地址时会列出编号供选择；不需要编辑源码或配置文件。只有蓝牙串口时会明确报错。若底板自动下载失败，脚本确认构建成功后会提示按住BOOT/IO0、按一下RST、等待1秒再松开BOOT，按Enter改用ROM下载；烧录成功后按RST启动。无需改源码或手动拼接烧录命令。

```text
YilianSense ESP32-CAM v0.1.0 · Portable Local Capture
[OK] 运行环境检查完成
[OK] ESP32-CAM 协议已识别
请输入热点名称：MyHotspot
请输入热点密码（隐藏输入）：
[OK] 本地接收服务已启动
[OK] ESP32-CAM 已连接热点并通过收图地址预检
采集时长：60分钟
采集间隔：4分钟
计划采集：15张
[01/15] 图片接收成功 · captures/2026-11-26/capture_0001.jpg
...
```

这段为预期终端示例，日期会自动变化。密码输入时不显示字符。首张在开始后第 4 分钟接收，最后一张在第 60 分钟接收。采集中保持电脑唤醒、热点开启、终端和 USB 连接运行；`Ctrl+C` 停止并保留已保存图片。本版本每次运行通过 USB 配置，不支持拔掉 USB 后自动重启采集。

## 图片保存

```text
captures/
  2026-11-26/
    capture_0001.jpg
    capture_0002.jpg
  2026-11-27/
    capture_0001.jpg
  reports/
    run_<local-time>_<random-id>.json
```

以**电脑实际收到完整图片时的本地日期**归档；跨午夜自动换目录，同日重跑从最大编号继续。原子保存不覆盖已有文件；同一会话内上传重试按序号去重。照片文件名和日期均为 ASCII。使用本地 NTFS、APFS 或 ext4 等支持硬链接的文件系统；不支持的存储介质会返回保存错误，不会假报收图成功。请勿将采集目录放在 FAT/exFAT 盘上。

每轮完成后生成不含凭证的 JSON 报告：计划数量、实际数量、运行秒数、通过状态及有限失败码。热点连接后会重新准备相机并实际试取JPEG，预检成功才开始计时，预检帧不保存。只有设备报告完成、图片足数且实际时长达到设置值时才判为通过。

## 检查与开发

```bash
python run.py --check
python run.py --build
python run.py --skip-upload
python run.py --duration 12 --interval 4
```

`--check` 不读取热点凭证、不烧录；`--build` 只编译。`--skip-upload` 用于板上已经烧录本版本的情况。短周期仅用于调试，不能替代正式 60 分钟验收。可通过 `--port` / `--bind` 指定存在于本机的串口/热点网卡地址，一般无需使用。

完成启动依赖安装后，运行测试：

```bash
# Windows
.venv\Scripts\python.exe -m unittest discover -s tests -v
# macOS / Linux
.venv/bin/python -m unittest discover -s tests -v
```

根目录职责：`src/` 和 `include/` 为固件；`server/` 为图片接收和存储；`scripts/` 为构建、设备检测与会话编排；`tests/` 为自动化测试；`docs/` 为部署和审计证据；`captures/` 为不上传的实验数据。`platformio.ini` 固定开发平台及库版本，`requirements.txt` 固定 Python 运行和构建依赖。

本地历史实验代码已移入被 Git 忽略的 `待处理/`，原采集数据、旧发行包和本机工具缓存仍保留在原目录，均不进入发布内容。协作者全新 Clone 无需这些目录。

## 连接与凭证

热点名称、密码和每轮随机鉴权 Token 仅用于本次运行，经 USB 传给设备。固件不将其保存到 NVS/Flash，也不包含本地 `include/yilian_config.h`。固件完成或收到停止命令后清理会话配置；电脑进程退出释放其内存。不记录原始串口内容或请求凭证，采集数据和运行报告不上传 Git。

JPEG 使用手机热点局域网内的 HTTP 传输，Token 用于会话鉴权，**不提供加密**。仅在自己的受控热点中使用，不做公网端口映射。Windows/macOS 防火墙首次可能请求允许 Python 入站连接；应仅允许当前可信网络，不需要关闭整个防火墙。

遇到问题见 [部署细节](docs/SETUP.md)、[故障排查](docs/TROUBLESHOOTING.md)、[设备协议](docs/API.md) 和 [测试计划](docs/TEST_PLAN.md)。
