"""Portable entry point; bootstrap a project-local environment before imports."""
from __future__ import annotations

import argparse
from importlib import metadata
import os
from pathlib import Path
import subprocess
import sys
import venv

ROOT = Path(__file__).resolve().parent


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="YilianSense ESP32-CAM · Portable Local Capture")
    result.add_argument("--duration", type=int, default=3600, help="采集秒数，默认3600")
    result.add_argument("--interval", type=int, default=20, help="间隔秒数，默认20")
    result.add_argument("--port", help="可选：串口；通常自动检测")
    result.add_argument("--bind", help="可选：本机热点IPv4；通常自动检测")
    result.add_argument("--check", action="store_true", help="只检查依赖、网络和串口，不烧录或输入凭证")
    result.add_argument("--build", action="store_true", help="只编译固件，不连接设备")
    result.add_argument("--skip-upload", action="store_true", help="已安装本版本固件时跳过烧录")
    result.add_argument("--force-upload", action="store_true", help="即使固件没有改动也强制重新烧录")
    return result


def bootstrap() -> int | None:
    if not (3, 10) <= sys.version_info[:2] <= (3, 13):
        raise RuntimeError("请按README安装 Python 3.10–3.13（新安装可用3.13）；当前版本不在支持范围。")
    environment = ROOT / ".venv"
    interpreter = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if Path(sys.prefix).resolve() != environment.resolve():
        if not interpreter.is_file():
            print("正在自动准备运行环境，首次启动可能需要几分钟，请保持窗口开启……", flush=True)
            venv.create(environment, with_pip=True)
        try:
            return subprocess.call([str(interpreter), str(ROOT / "run.py"), *sys.argv[1:]], cwd=ROOT)
        except KeyboardInterrupt:
            # Ctrl+C reaches every process in the console group. Stay quiet here
            # so the shutdown message is printed only once, by the child.
            return 130
    requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    missing = []
    for line in requirements.splitlines():
        if not line or line.startswith("#"):
            continue
        name, version = line.split("==", 1)
        try:
            installed = metadata.version(name)
        except metadata.PackageNotFoundError:
            installed = None
        if installed != version:
            missing.append(line)
    if missing:
        print("正在安装固定版本依赖（首次运行需要联网）……", flush=True)
        # No global install, credential arguments, or user-specific package indexes.
        command = [sys.executable, "-m", "pip", "--isolated", "install", "-r", str(ROOT / "requirements.txt")]
        if subprocess.call(command, cwd=ROOT) != 0:
            raise RuntimeError("依赖安装失败：检查网络、PyPI访问及Python venv/pip组件后重试。")
    return None


def main() -> int:
    arguments = parser().parse_args()
    if not 2 <= arguments.interval <= arguments.duration <= 86400 or arguments.duration // arguments.interval > 1000:
        parser().error("要求 2 <= interval <= duration <= 86400，计划图片数不超过1000")
    try:
        result = bootstrap()
        if result is not None:
            return result
        from scripts.launcher import run, UserCancelled
        try:
            return run(arguments, ROOT)
        except UserCancelled:
            print("已取消设置，本轮没有开始拍照；已有照片保留。")
            return 0
    except KeyboardInterrupt:
        print("\n已停止采集。已保存图片保留。")
        return 130
    except (OSError, RuntimeError, ValueError) as error:
        print(f"[ERROR] {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
