"""USB runtime configuration and LAN JPEG capture orchestration."""
from __future__ import annotations

from datetime import datetime
import getpass
import hashlib
import ipaddress
import json
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
import warnings

import psutil
import serial
from serial.tools import list_ports

PROTOCOL = "yiliansense/1"
USB_BRIDGES = {(0x1A86, 0x7523), (0x1A86, 0x5523), (0x10C4, 0xEA60),
               (0x0403, 0x6001), (0x0403, 0x6015), (0x303A, 0x1001)}
LAN_NETWORKS = [ipaddress.ip_network(value) for value in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]


class UserCancelled(Exception):
    """The user left the setup wizard before starting capture."""


def confirm_action(prompt: str) -> bool:
    if not sys.stdin.isatty():
        raise RuntimeError("请在终端窗口直接运行 python run.py，按提示操作；不能通过管道自动确认。")
    while True:
        try:
            answer = input(prompt).strip().lower()
        except EOFError:
            return False
        if answer in {"", "y", "yes", "是", "继续", "开始"}:
            return True
        if answer in {"n", "no", "q", "否", "取消", "退出"}:
            return False
        print("请直接按Enter（回车键）继续，或输入n再按Enter取消。")


def wait_for_action(prompt: str) -> None:
    if not confirm_action(prompt):
        raise UserCancelled()


def confirm_capture() -> bool:
    return confirm_action("现在开始拍照并自动保存到电脑吗？按Enter开始，输入n取消：")


def private_ipv4(address: str) -> bool:
    try:
        ip = ipaddress.IPv4Address(address)
        return any(ip in network for network in LAN_NETWORKS)
    except ipaddress.AddressValueError:
        return False


def network_candidates() -> list[tuple[str, str]]:
    stats = psutil.net_if_stats()
    return sorted({(name, address.address) for name, addresses in psutil.net_if_addrs().items()
                   if name in stats and stats[name].isup for address in addresses
                   if address.family == socket.AF_INET and private_ipv4(address.address)})


def choose(options: list, describe, prompt: str):
    if len(options) == 1:
        return options[0]
    if not options:
        raise RuntimeError(prompt)
    if not sys.stdin.isatty():
        raise RuntimeError("检测到多个候选项，请在交互终端选择，或通过 --port/--bind 指定。")
    print(prompt)
    for index, item in enumerate(options, 1):
        print(f"  {index}. {describe(item)}")
    while True:
        selected = input("请选择编号：").strip()
        if selected.isdigit() and 1 <= int(selected) <= len(options):
            return options[int(selected) - 1]
        print("请输入列表中的有效编号。")


def select_address(requested: str | None) -> str:
    candidates = network_candidates()
    if requested:
        if not private_ipv4(requested) or requested not in [ip for _, ip in candidates]:
            raise RuntimeError("--bind 必须是本机已启用网卡的局域网IPv4地址。")
        return requested
    # A VM/VPN address is often active alongside the only real Wi-Fi adapter.
    # Prefer a uniquely identifiable Wi-Fi interface; ambiguous real adapters
    # still require a choice, never a guessed IP or a fixed address.
    virtual_names = ("virtual", "vmware", "vmnet", "vethernet", "wsl", "docker", "loopback",
                     "vpn", "utun", "vbox", "tailscale", "zerotier")
    wifi = [row for row in candidates
            if any(term in row[0].lower() for term in ("wi-fi", "wifi", "wlan", "wireless", "无线"))
            or row[0].lower().startswith(("wlp", "wlx"))]
    wifi = [row for row in wifi if not any(term in row[0].lower() for term in virtual_names)]
    if len(wifi) == 1:
        print(f"[OK] 已自动找到电脑的无线网络连接：{wifi[0][0]}", flush=True)
        return wifi[0][1]
    return choose(candidates, lambda row: f"{row[0]}（地址由程序填写：{row[1]}）",
                  "请选择电脑连接手机热点时使用的网络，通常名称含Wi-Fi、WLAN或无线。\n"
                  "不要选择VMware、WSL等虚拟网络；若列表为空，请先让电脑连接手机的2.4GHz热点。")[1]


def serial_candidates() -> list:
    return sorted((port for port in list_ports.comports()
                   if (port.vid is not None and port.pid is not None) or
                   (port.vid, port.pid) in USB_BRIDGES or
                   any(term in (port.description or "").lower() for term in ("cp210", "ch340", "ch910", "ft232", "esp32"))),
                  key=lambda port: port.device)


def select_port(requested: str | None) -> str:
    if requested:
        if requested not in [port.device for port in list_ports.comports()]:
            raise RuntimeError("指定串口不存在；请检查USB数据线、转串口驱动和设备连接。")
        return requested
    candidates = serial_candidates()
    if not candidates:
        raise RuntimeError("电脑还没检测到ESP32-CAM的USB连接。请用能传数据的USB线把板子接到电脑，"
                           "等待驱动安装完成，并关闭其他连接板子的程序。")
    return choose(candidates, lambda port: f"{port.description}（设备编号：{port.device}）",
                  "请选择刚用USB连接的ESP32-CAM。若不清楚，请先拔掉其他USB串口设备再重试。\n"
                  "若无候选项，请检查USB数据线、驱动和供电；关闭其他正在连接这块板的程序。").device


class Device:
    # Class-level default: instances built with __new__ (tests, recovered
    # handles) and fakes are still treated as "serial connected".
    lost = False

    def __init__(self, port: str):
        try:
            # Keep RTS/DTR inactive: opening a monitor must not hold EN/boot low.
            self.serial = serial.Serial(port=None, baudrate=115200, timeout=0.25, write_timeout=5)
            self.serial.dtr = False
            self.serial.rts = False
            self.serial.port = port
            self.serial.open()
        except serial.SerialException as error:
            raise RuntimeError("无法打开串口：关闭串口监视器，检查权限/驱动（Linux需dialout组）。") from error
        self.buffer = bytearray()
        # Set once the port disappears (for example when the board is switched
        # from USB power to a standalone supply). Capture continues on the board.
        self.lost = False

    def send(self, command: str, **values) -> bool:
        if self.lost:
            return False
        payload = json.dumps({"command": command, **values}, ensure_ascii=True).encode("ascii") + b"\n"
        try:
            self.serial.write(payload)
            self.serial.flush()
            return True
        except (OSError, serial.SerialException):
            self.lost = True
            return False

    def event(self) -> dict | None:
        if self.lost:
            return None
        try:
            self.buffer.extend(self.serial.read(max(1, min(self.serial.in_waiting, 4096))))
        except (OSError, serial.SerialException):
            self.lost = True
            return None
        if len(self.buffer) > 16384:
            self.buffer.clear()
        while b"\n" in self.buffer:
            line, _, rest = self.buffer.partition(b"\n")
            self.buffer[:] = rest
            try:
                value = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if isinstance(value, dict) and value.get("protocol") == PROTOCOL:
                return value
        return None

    def wait(self, event: str, timeout: float, *, hello: bool = False) -> dict:
        deadline = time.monotonic() + timeout
        next_hello = 0.0
        while time.monotonic() < deadline:
            if hello and time.monotonic() >= next_hello:
                self.send("hello")
                next_hello = time.monotonic() + 2
            value = self.event()
            if value and value.get("event") == event:
                return value
            if value and value.get("event") == "error":
                if value.get("code") == "camera_startup_failed":
                    raise RuntimeError("相机在热点连接后的取帧预检失败；检查相机排线和供电后重试，本轮尚未开始。")
                if value.get("code") == "receiver_unreachable":
                    raise RuntimeError("板子暂时无法把数据送到电脑。请确认电脑也连着同一个手机热点，"
                                       "并允许Python通过当前热点网络；不需要重新烧录。")
                if value.get("code") == "receiver_not_ready":
                    raise RuntimeError("热点连接已中断，本轮尚未开始。请保持手机热点开启，"
                                       "运行 python run.py --skip-upload 重新连接。")
                raise RuntimeError("设备拒绝操作，请确认烧录本版本、相机连接与参数范围。")
        hints = {
            "ready": "板子还没有启动程序。请松开BOOT，只按一下RESET；仍无响应时正常拔插USB，不按任何键。",
            "configured": "未收到板子的设置确认。请保持USB连接，关闭其他连接板子的程序后重试。",
            "reachable": "板子未能连接电脑。确认电脑和板子使用同一个2.4GHz手机热点，核对热点密码并允许Python局域网通信。",
            "started": "相机准备超时，本轮尚未开始。请检查相机排线和稳定5V供电后重试。",
        }
        raise RuntimeError(hints.get(event, "等待板子回应超时，请检查USB连接和供电。"))

    def close(self) -> None:
        try:
            if not self.lost:
                self.send("stop")
        except (OSError, serial.SerialException):
            pass
        finally:
            try:
                self.serial.close()
            except (OSError, serial.SerialException):
                pass


def address_is_local(address: str) -> bool:
    """True when this PC still owns that hotspot IPv4 (adapter may have moved)."""
    return address in [ip for _, ip in network_candidates()]


def find_reconnected_port() -> str:
    print("正在查找USB设备，电脑识别新插入的设备可能需要几秒……", flush=True)
    while True:
        for attempt in range(16):
            try:
                return select_port(None)
            except RuntimeError:
                if not sys.stdin.isatty():
                    raise
                if attempt < 15:
                    time.sleep(0.5)
        print("仍未找到USB设备。请确认使用数据线并等待驱动安装完成，程序会保留当前进度。", flush=True)
        wait_for_action("检查后按Enter再次查找，输入n取消：")


def connect_device(port: str) -> Device:
    while True:
        device = None
        try:
            print("正在确认板子已经启动，请稍等……", flush=True)
            device = Device(port)
            ready = device.wait("ready", 12, hello=True)
        except (OSError, RuntimeError):
            if device is not None:
                device.serial.close()
            print("尚未收到板子的启动确认，当前还没有开始拍照。\n"
                  "1. 松开BOOT和RESET。\n"
                  "2. 只按一下RESET，不要按BOOT。\n"
                  "3. 如果仍无响应，将USB拔下再正常插回，不按任何键。", flush=True)
            wait_for_action("完成后按Enter自动重新查找板子，输入n取消：")
            port = find_reconnected_port()
            continue
        if ready.get("firmware") != "0.1.0":
            device.serial.close()
            raise RuntimeError("板子里的程序与本项目不匹配。请运行 python run.py，按BOOT/RESET提示重新安装。")
        print("[OK] 板子已启动并与电脑连接成功", flush=True)
        return device


def firmware_fingerprint(root: Path) -> str:
    """Hash of the firmware sources, used to skip pointless re-flashing."""
    digest = hashlib.sha256()
    for pattern in ("platformio.ini", "src/*", "include/*"):
        for path in sorted(root.glob(pattern)):
            if path.is_file():
                digest.update(path.relative_to(root).as_posix().encode("utf-8"))
                digest.update(b"\0")
                digest.update(path.read_bytes())
                digest.update(b"\0")
    return digest.hexdigest()


def firmware_is_current(root: Path) -> bool:
    stamp = root / ".pio" / "yilian_firmware.sha256"
    try:
        return stamp.read_text(encoding="utf-8").strip() == firmware_fingerprint(root)
    except OSError:
        return False


def mark_firmware_uploaded(root: Path) -> None:
    stamp = root / ".pio" / "yilian_firmware.sha256"
    try:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(firmware_fingerprint(root), encoding="utf-8")
    except OSError:
        pass


def build(root: Path, port: str | None = None) -> str | None:
    build_command = [sys.executable, "-m", "platformio", "run", "-e", "esp32cam"]
    print("正在自动准备板子程序。首次需要下载工具，可能等待几分钟。\n"
          "下面的英文安装/编译信息无需操作；请等到出现按键指引再按板子。", flush=True)
    environment = dict(__import__("os").environ, PLATFORMIO_CORE_DIR=str(root / ".platformio"))
    if subprocess.call(build_command, cwd=root, env=environment) != 0:
        raise RuntimeError("板子程序准备失败，尚未烧录。请检查网络是否可下载依赖，保留上方错误信息后重试。")
    print("[OK] 板子程序已准备好", flush=True)
    if port is None:
        return None
    core = root / ".platformio" / "packages"
    artifacts = root / ".pio" / "build" / "esp32cam"
    images = [("0x1000", artifacts / "bootloader.bin"),
              ("0x8000", artifacts / "partitions.bin"),
              ("0xe000", core / "framework-arduinoespressif32" / "tools" / "partitions" / "boot_app0.bin"),
              ("0x10000", artifacts / "firmware.bin")]
    esptool = core / "tool-esptoolpy" / "esptool.py"
    if not esptool.is_file() or any(not image.is_file() for _, image in images):
        raise RuntimeError("手动烧录工具或构建产物缺失，请重新构建后重试。")
    if not sys.stdin.isatty():
        raise RuntimeError("烧录需要按BOOT/RESET并在终端确认。请在终端直接运行 python run.py。")
    while True:
        print("\n现在把程序安装到板子（烧录）。只用BOOT和RESET两个按键，不需要接跳线。\n"
              "1. 保持USB连接。\n"
              "2. 按住BOOT，一直不要松手。\n"
              "3. 保持按住BOOT，按一下RESET，再松开RESET。\n"
              "4. 等待约1秒，再松开BOOT。\n"
              "5. 现在不要再按RESET，也不要拔USB。\n"
              "RESET有些板上标作RST，指的是同一个复位按键。", flush=True)
        wait_for_action("按键操作完成后按Enter，程序会自动烧录；输入n取消：")
        manual = [sys.executable, str(esptool), "--chip", "esp32", "--port", port,
                  "--baud", "115200", "--before", "no_reset", "--after", "no_reset", "--no-stub",
                  "write_flash", "--flash_mode", "dio", "--flash_freq", "40m", "--flash_size", "4MB"]
        for offset, image in images:
            manual += [offset, str(image)]
        print("正在烧录，请不要拔USB或按任何按键。下面的百分比可能重复从0开始，这是分段写入。", flush=True)
        if subprocess.call(manual, cwd=root, env=environment) == 0:
            break
        print("这次烧录没有完成。请检查数据线与供电，随后重新按上述BOOT/RESET顺序操作。\n"
              "可以重试；已有照片不会被覆盖。", flush=True)
        wait_for_action("准备重试请按Enter，程序会重新查找板子；输入n取消：")
        port = find_reconnected_port()
    print("[OK] 程序已写入并校验成功。接下来启动板子，不是进入烧录模式。\n"
          "松开所有按键，只按一下RESET，不要按BOOT。", flush=True)
    wait_for_action("按过RESET后按Enter，程序会自动连接板子；输入n取消：")
    return port


def credentials() -> tuple[str, str]:
    if not sys.stdin.isatty():
        raise RuntimeError("热点凭证必须在交互终端输入，不支持管道或命令行密码。")
    ssid = input("请输入热点名称：")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            password = getpass.getpass("请输入热点密码（隐藏输入）：")
        except getpass.GetPassWarning as error:
            raise RuntimeError("终端不支持隐藏密码，请使用系统终端直接运行 python run.py。") from error
    if not 1 <= len(ssid.encode("utf-8")) <= 32 or any(char in ssid for char in "\r\n\x00"):
        raise ValueError("热点名称必须为1–32 UTF-8字节且不含控制字符。")
    if not 8 <= len(password) <= 63 or not all(32 <= ord(char) <= 126 for char in password):
        raise ValueError("手机热点密码须为8–63个ASCII可打印字符。")
    return ssid, password


def display_duration(seconds: int) -> str:
    return f"{seconds // 60}分钟" if seconds % 60 == 0 else f"{seconds}秒"


def run(args, root: Path) -> int:
    print("\nYilianSense ESP32-CAM v0.1.0 · Portable Local Capture", flush=True)
    if args.build:
        build(root)
        return 0
    address = select_address(args.bind)
    port = select_port(args.port) if args.port or args.check else find_reconnected_port()
    print("[OK] 电脑网络与USB连接检查完成", flush=True)
    if args.check:
        print(f"接收地址：{address} · USB设备编号：{port}")
        print("USB转串口候选已发现；设备型号需烧录握手后确认。")
        return 0
    if not args.skip_upload:
        force = getattr(args, "force_upload", False)
        if force or not firmware_is_current(root):
            port = build(root, port) or port
            mark_firmware_uploaded(root)
        else:
            print("[OK] 固件没有改动，跳过重新烧录（要强制重烧请加 --force-upload）", flush=True)
    try:
        device = connect_device(port)
    except RuntimeError:
        # The board may have been erased or still runs an older build; flash
        # once automatically instead of dead-ending on a version mismatch.
        if args.skip_upload:
            raise
        print("[WARN] 板子未响应或固件不匹配，正在重新烧录固件……", flush=True)
        port = build(root, port) or port
        mark_firmware_uploaded(root)
        device = connect_device(port)
    try:
        ssid, password = credentials()
        # The hotspot adapter can change address (or drop) while the wizard is
        # running; binding to a stale value raises WinError 10049. Re-detect
        # before the receiver is opened.
        if not address_is_local(address):
            print("[WARN] 电脑热点地址已变化，正在重新检测 Wi-Fi 网卡……", flush=True)
            address = select_address(args.bind)
        from server.receiver import CaptureServer
        planned = args.duration // args.interval
        token = secrets.token_hex(32)
        def received(path: Path, count: int) -> None:
            print(f"[{count:02d}/{planned:02d}] 图片接收成功 · {path.relative_to(root)}", flush=True)
        with CaptureServer(root / "captures", token=token, expected_count=planned,
                           host=address, port=0, on_capture=received) as server:
            print("[OK] 本地接收服务已启动", flush=True)
            try:
                # 首先通过 USB 串口发送 configure 命令，让 ESP32 连接 WiFi
                device.send("configure", ssid=ssid, password=password,
                            receiver_url=f"http://{address}:{server.port}", token=token,
                            duration_seconds=args.duration, interval_seconds=args.interval)
            finally:
                ssid = password = ""
            device.wait("configured", 10)
            device.wait("reachable", 90)
            if not server.ready_event.wait(5):
                raise RuntimeError("设备尚未通过本地HTTP连通性检查；检查热点隔离与系统防火墙。")
            print("[OK] ESP32-CAM 已连接热点并通过收图地址预检", flush=True)
            print(f"采集时长：{display_duration(args.duration)}\n采集间隔：{display_duration(args.interval)}\n"
                  f"计划采集：{planned}张\n保存目录：{root / 'captures' / datetime.now().strftime('%Y-%m-%d')}\n"
                  "当前还没有开始拍照。开始后会自动保存图片，不需要再运行下载命令。", flush=True)
            if not confirm_capture():
                print("已取消，本轮没有开始拍照；已有照片保留。", flush=True)
                return 0
            device.send("start")
            device.wait("started", 30)
            started = time.monotonic()
            started_local = datetime.now().isoformat()
            print("[OK] 相机已通过实际取帧预检，开始采集计时\n"
                  f"第一张约在{display_duration(args.interval)}后自动保存。无需再按板子或输入命令。\n"
                  "可以拔掉USB，用充电宝或充电头给板子单独供电：板子会从已保存的计划\n"
                  "自动重连热点并继续拍照。请保持电脑唤醒、热点开启，按Ctrl+C可停止。", flush=True)
            complete = None
            failures = []
            next_wait_notice = started + 30
            serial_notice_shown = False
            while time.monotonic() - started < args.duration + 900:
                event = device.event()
                if event and event.get("event") == "complete":
                    complete = event
                    break
                if event and event.get("event") == "failed":
                    index = event.get("index")
                    status = event.get("http_status")
                    code = event.get("code")
                    safe_codes = {"wifi_disconnected", "camera_capture_failed", "upload_failed"}
                    safe_code = code if isinstance(code, str) and code in safe_codes else "unknown"
                    byte_count = event.get("bytes")
                    failures.append({"index": index if type(index) is int else None,
                                     "http_status": status if type(status) is int else None,
                                     "code": safe_code,
                                     "bytes": byte_count if type(byte_count) is int else None})
                    print(f"[WARN] 第{index if type(index) is int else '?'}张采集/上传失败 · "
                          f"{safe_code} · HTTP {status if type(status) is int else '?'} · "
                          f"{byte_count if type(byte_count) is int else '?'} bytes", flush=True)
                if event and event.get("event") == "ready" and complete is None:
                    # The board rebooted (e.g. switched to external power). It
                    # reloads the saved plan and resumes on its own, so restart
                    # the local countdown instead of failing the run.
                    started = time.monotonic()
                    print("[提示] 板子重新启动，已自动续拍；接收计数从 0 重新开始。", flush=True)
                    next_wait_notice = started + 30
                lost = getattr(device, "lost", False)
                if lost and not serial_notice_shown:
                    serial_notice_shown = True
                    print("[OK] USB串口已断开，程序改为按接收数量统计；板子仍在独立拍照。", flush=True)
                # Only a missing serial link lets arrivals alone end the run; on
                # a live link the board's own "complete" event is the authority,
                # so a saved-but-unacknowledged image still fails acceptance.
                if (complete is None and lost and server.received_count >= planned
                        and time.monotonic() - started >= args.duration):
                    break
                if lost:
                    time.sleep(0.5)
                if time.monotonic() >= next_wait_notice:
                    print(f"[等待中] 已保存 {server.received_count}/{planned} 张，仍在自动采集，请保持窗口开启。", flush=True)
                    next_wait_notice = time.monotonic() + 30
            elapsed = round(time.monotonic() - started, 2)
            if getattr(device, "lost", False):
                # The board runs on its own supply without any serial feedback,
                # so acceptance rests on the images that actually arrived.
                success = bool(server.received_count == planned and elapsed >= args.duration)
            else:
                complete_ok = complete is not None and (
                    complete.get("planned") == planned and complete.get("succeeded") == planned
                    and complete.get("failed") == 0)
                success = bool(server.received_count == planned and elapsed >= args.duration
                               and complete_ok)
            report = {"version": "0.1.0", "started_local": started_local,
                      "duration_seconds": args.duration, "interval_seconds": args.interval,
                      "planned": planned, "received": server.received_count,
                      "elapsed_seconds": elapsed, "passed": success, "failures": failures}
            # No credentials, tokens, or raw serial logs enter the report.
            reports = root / "captures" / "reports"
            reports.mkdir(parents=True, exist_ok=True)
            report_path = reports / f"run_{datetime.now():%Y%m%d_%H%M%S}_{secrets.token_hex(4)}.json"
            with report_path.open("x", encoding="utf-8") as output:
                json.dump(report, output, indent=2)
            print(f"{'[OK]' if success else '[FAIL]'} 本轮接收 {server.received_count}/{planned} 张；"
                  f"\n照片文件夹：{root / 'captures'}\n本轮记录：{report_path}", flush=True)
            if server.last_error:
                print(f"[WARN] 接收器诊断：{server.last_error}", flush=True)
            return 0 if success else 1
    finally:
        device.close()
