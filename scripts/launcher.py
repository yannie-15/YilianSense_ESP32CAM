"""USB runtime configuration and LAN JPEG capture orchestration."""
from __future__ import annotations

from datetime import datetime
import getpass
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
    return choose(candidates, lambda row: f"{row[0]} · {row[1]}",
                  "请选择连接手机热点的网卡；若列表为空，请先让电脑连接手机的2.4GHz热点。")[1]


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
    return choose(serial_candidates(), lambda port: f"{port.device} · {port.description}",
                  "请选择ESP32-CAM的USB转串口；若无候选项，请检查USB数据线、驱动和供电。\n"
                  "ESP32-CAM原板不自带USB，需要USB转串口底板。关闭占用串口的监视器。").device


class Device:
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

    def send(self, command: str, **values) -> None:
        payload = json.dumps({"command": command, **values}, ensure_ascii=True).encode("ascii") + b"\n"
        self.serial.write(payload)
        self.serial.flush()

    def event(self) -> dict | None:
        self.buffer.extend(self.serial.read(max(1, min(self.serial.in_waiting, 4096))))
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
                raise RuntimeError("设备拒绝操作，请确认烧录本版本、相机连接与参数范围。")
        raise RuntimeError(f"等待设备 {event} 超时：检查复位/IO0、热点2.4GHz、密码、局域网隔离和防火墙。")

    def close(self) -> None:
        try:
            self.send("stop")
        finally:
            self.serial.close()


def build(root: Path, port: str | None = None) -> None:
    build_command = [sys.executable, "-m", "platformio", "run", "-e", "esp32cam"]
    command = list(build_command)
    if port:
        command += ["-t", "upload", "--upload-port", port]
        print("正在编译并烧录。手动底板请按README将IO0接GND并复位进入下载模式。", flush=True)
    environment = dict(__import__("os").environ, PLATFORMIO_CORE_DIR=str(root / ".platformio"))
    if subprocess.call(command, cwd=root, env=environment) == 0:
        return
    if not port or not sys.stdin.isatty():
        raise RuntimeError("固件编译/烧录失败。检查网络、工具链、USB驱动及下载模式（IO0接GND后复位）。")
    # The combined build/upload may fail during compilation. Never flash a
    # stale binary on that path: independently require a successful build.
    if subprocess.call(build_command, cwd=root, env=environment) != 0:
        raise RuntimeError("固件编译失败，未尝试手动烧录；请先修复构建错误。")
    core = root / ".platformio" / "packages"
    artifacts = root / ".pio" / "build" / "esp32cam"
    images = [("0x1000", artifacts / "bootloader.bin"),
              ("0x8000", artifacts / "partitions.bin"),
              ("0xe000", core / "framework-arduinoespressif32" / "tools" / "partitions" / "boot_app0.bin"),
              ("0x10000", artifacts / "firmware.bin")]
    esptool = core / "tool-esptoolpy" / "esptool.py"
    if not esptool.is_file() or any(not image.is_file() for _, image in images):
        raise RuntimeError("手动烧录工具或构建产物缺失，请重新构建后重试。")
    print("自动下载失败，将使用ROM下载方式。按住BOOT/IO0，按一下RST，等待1秒后松开BOOT；不要再复位。", flush=True)
    input("完成后按Enter继续烧录：")
    manual = [sys.executable, str(esptool), "--chip", "esp32", "--port", port,
              "--baud", "115200", "--before", "no_reset", "--after", "no_reset", "--no-stub",
              "write_flash", "--flash_mode", "dio", "--flash_freq", "40m", "--flash_size", "4MB"]
    for offset, image in images:
        manual += [offset, str(image)]
    if subprocess.call(manual, cwd=root, env=environment) != 0:
        raise RuntimeError("ROM烧录失败；检查BOOT/RST操作、USB串口与供电。已有采集数据保留。")
    input("ROM烧录完成。松开BOOT/断开IO0-GND，按一下RST启动，然后按Enter继续：")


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
    port = select_port(args.port)
    print(f"[OK] 运行环境检查完成 · 接收地址 {address} · 串口 {port}", flush=True)
    if args.check:
        print("USB转串口候选已发现；设备型号需烧录握手后确认。")
        return 0
    if not args.skip_upload:
        build(root, port)
        print("[OK] 烧录完成，等待设备握手……", flush=True)
    device = Device(port)
    try:
        ready = device.wait("ready", 45, hello=True)
        if ready.get("firmware") != "0.1.0":
            raise RuntimeError("设备固件版本不匹配，请重新运行并取消 --skip-upload。")
        print("[OK] ESP32-CAM 协议已识别", flush=True)
        ssid, password = credentials()
        from server.receiver import CaptureServer
        planned = args.duration // args.interval
        token = secrets.token_hex(32)
        def received(path: Path, count: int) -> None:
            print(f"[{count:02d}/{planned:02d}] 图片接收成功 · {path.relative_to(root)}", flush=True)
        with CaptureServer(root / "captures", token=token, expected_count=planned,
                           host=address, port=0, on_capture=received) as server:
            print("[OK] 本地接收服务已启动", flush=True)
            try:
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
                  f"计划采集：{planned}张\n保存目录：captures/{datetime.now():%Y-%m-%d}/\n"
                  "第一张将在一个采集间隔后接收。采集中保持此终端、电脑和USB连接运行。", flush=True)
            device.send("start")
            device.wait("started", 30)
            started = time.monotonic()
            started_local = datetime.now().isoformat()
            print("[OK] 相机已通过实际取帧预检，开始采集计时", flush=True)
            complete = None
            failures = []
            while time.monotonic() - started < args.duration + 120:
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
                if event and event.get("event") == "ready":
                    raise RuntimeError("设备在采集期间重启：检查供电，已有图片保留，本轮验收不通过。")
            elapsed = round(time.monotonic() - started, 2)
            success = bool(complete and elapsed >= args.duration and
                           server.received_count == planned and complete.get("planned") == planned and
                           complete.get("succeeded") == planned and complete.get("failed") == 0)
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
                  f"记录：{report_path.relative_to(root)}", flush=True)
            if server.last_error:
                print(f"[WARN] 接收器诊断：{server.last_error}", flush=True)
            return 0 if success else 1
    finally:
        device.close()
