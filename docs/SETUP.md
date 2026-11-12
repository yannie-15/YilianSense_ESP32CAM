# 安装、配置、烧录与首次运行

## 1. 所需物品

- 常见 AI-Thinker ESP32-CAM + OV2640。
- ESP32-CAM-MB（CH340 等 USB 转串口）或可靠的 5 V USB-UART 下载器。
- 数据线和稳定 USB 供电。
- 2.4 GHz WPA/WPA2-Personal Wi-Fi、手机热点，或启用固件 AP 回退。
- VS Code + PlatformIO IDE；Arduino IDE 是迁移备选。

CH340 只提供 USB 转串口与下载通道。普通固件运行时，图片仍通过 Wi-Fi 传输，不能把 MB 底板当作 USB 摄像头。

## 2. 创建私有配置

PowerShell：

```powershell
Copy-Item include\config.example.h include\yilian_config.h
```

编辑 `include/yilian_config.h`：

1. 填写 2.4 GHz Wi-Fi SSID 和密码；ESP32 不支持 5 GHz。
2. 决定 STA 失败后是否启用 AP 回退，并设置至少 8 位 AP 密码。
3. 如需 `POST /config` 或 `POST /light`，生成随机、不可猜的 API token，再显式开启副作用接口。
4. 没有补光硬件时保持灯光编译开关关闭。

若没有 `yilian_config.h`，工程仍应使用模板中的安全开发默认值编译：不含私人 Wi-Fi、不开副作用接口；具体行为以模板注释为准。不要把真实 `yilian_config.h` 提交 Git。

STA 与 AP：

- STA：设备加入现有 2.4 GHz 路由器/热点，电脑也加入同一网络，串口会显示路由器分配的 IP。
- AP：设备自己建立临时 Wi-Fi，电脑连接它，常见地址为 `192.168.4.1`；适合第一阶段近距离调试，不等同于生产网络。

多数校园网的网页认证、802.1X 或客户端隔离不适合 ESP32。第一轮用手机 2.4 GHz 热点或自有本地路由器，不要先把问题混入校园网认证链路。

## 3. PlatformIO 编译

在 VS Code 中打开仓库根目录，等待 PlatformIO 安装 `platformio.ini` 固定的工具链，然后运行 **PlatformIO: Build**。

命令行（已安装 PlatformIO Core）：

```powershell
pio run
```

工具链下载需要网络。成功编译只证明源码和该版本工具链兼容，不证明摄像头、PSRAM、供电和引脚已在实物验证。

## 4. 烧录

1. 断电插好 OV2640 排线，确认触点方向和锁扣。
2. 将 ESP32-CAM 正确插入 MB 底板，再连接 USB。
3. 在 PlatformIO 选择正确 COM 端口后执行：

   ```powershell
   pio run -t upload
   ```

4. 若 MB 底板不能自动进入下载模式：断电，将 GPIO0 拉低到 GND，重新上电/复位后上传；上传完成后断电、解除 GPIO0 与 GND，再重新上电运行。不同克隆板操作可能不同，以实物丝印/原理图为准。
5. 打开 115200 baud 串口：

   ```powershell
   pio device monitor
   ```

不要在运行时随意拔插摄像头排线。

## 5. 首次运行验收

串口应依次显示目标板型、PSRAM 检测、摄像头初始化、联网状态、IP 和 HTTP 端口。把日志中的 IP 代入下列 URL 逐项测试：

```text
http://设备IP/health
http://设备IP/capture
http://设备IP/stream
http://设备IP/config
```

然后运行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe scripts\capture_test.py http://设备IP
```

按 `s` 保存一张，按 `q` 或 Esc 退出。保存图像能证明基础采集/传输/解码链路，但不能证明真实洗衣机面板 OCR 有效。

## 6. Arduino IDE 可行迁移

PlatformIO 是本项目唯一经过版本锁定的主构建方式。若必须使用 Arduino IDE：

1. 按 Espressif 官方方式安装 Arduino-ESP32 **2.0.17**；本项目的 PlatformIO 基线为 `espressif32@6.12.0`。
2. 通过 Arduino Library Manager 安装 **ArduinoJson 6.21.5**，不要使用未经本项目验证的浮动版本。
3. 选择 **AI Thinker ESP32-CAM**，启用 PSRAM，选择合适的 4 MB Flash/分区设置。
4. 新建同名 sketch 目录和一个最小 `.ino` 文件，把 `src/*.cpp` 与 `include/*.h` 放到该 sketch 目录，保留 `setup()`/`loop()` 的唯一实现，调整私有配置。
5. 选择正确端口并按上一节进入下载模式。

Arduino IDE 的核心版本、编译选项和多文件布局若与 PlatformIO 不同，需重新编译验证，不能直接继承 PlatformIO 的结论。

