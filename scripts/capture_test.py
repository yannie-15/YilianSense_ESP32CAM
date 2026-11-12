#!/usr/bin/env python3
"""衣联智感 ESP32-CAM 最小联调客户端。

只负责从 /capture 拉取、解码、显示和保存 JPEG，不包含 OCR。
"""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
import requests


@dataclass
class Stats:
    attempts: int = 0
    successes: int = 0
    failures: int = 0
    total_latency_ms: float = 0.0
    started_at: float = 0.0

    def start(self) -> None:
        self.started_at = time.monotonic()

    @property
    def success_rate(self) -> float:
        return 100.0 * self.successes / self.attempts if self.attempts else 0.0

    @property
    def average_latency_ms(self) -> float:
        return self.total_latency_ms / self.successes if self.successes else 0.0

    @property
    def end_to_end_fps(self) -> float:
        elapsed = time.monotonic() - self.started_at
        return self.successes / elapsed if elapsed > 0 else 0.0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="定期获取 ESP32-CAM /capture JPEG；按 s 保存，按 q 或 Esc 退出。"
    )
    parser.add_argument(
        "base_url",
        help="设备地址，例如 http://192.168.1.42 或 AP 模式下 http://192.168.4.1",
    )
    parser.add_argument("--interval", type=float, default=0.5, help="两次请求的最小间隔秒数，默认 0.5")
    parser.add_argument("--connect-timeout", type=float, default=3.0, help="连接超时秒数，默认 3")
    parser.add_argument("--read-timeout", type=float, default=8.0, help="读取超时秒数，默认 8")
    parser.add_argument("--retry-max", type=float, default=10.0, help="失败退避最大秒数，默认 10")
    parser.add_argument("--save-dir", type=Path, default=Path("captures"), help="保存目录")
    parser.add_argument("--save-every", type=int, default=0, help="每 N 张自动保存；0 表示仅按键保存")
    parser.add_argument("--max-frames", type=int, default=0, help="成功 N 张后退出；0 表示一直运行")
    parser.add_argument("--headless", action="store_true", help="不创建 OpenCV 窗口，适合长时间测试")
    return parser.parse_args()


def save_frame(frame: np.ndarray, save_dir: Path, sequence: int) -> Path:
    save_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
    path = save_dir / f"capture_{stamp}_{sequence:06d}.jpg"
    if not cv2.imwrite(str(path), frame):
        raise OSError(f"OpenCV 无法写入 {path}")
    return path


def print_summary(stats: Stats) -> None:
    print(
        "\n统计："
        f"请求={stats.attempts}，成功={stats.successes}，失败={stats.failures}，"
        f"成功率={stats.success_rate:.2f}% ，平均请求耗时={stats.average_latency_ms:.1f} ms，"
        f"电脑端完整循环帧率={stats.end_to_end_fps:.2f} fps"
    )


def main() -> int:
    args = parse_args()
    if args.interval < 0 or args.connect_timeout <= 0 or args.read_timeout <= 0:
        print("错误：interval 不能为负，timeout 必须大于 0。", file=sys.stderr)
        return 2
    if args.save_every < 0 or args.max_frames < 0 or args.retry_max <= 0:
        print("错误：save-every/max-frames 不能为负，retry-max 必须大于 0。", file=sys.stderr)
        return 2

    capture_url = f"{args.base_url.rstrip('/')}/capture"
    session = requests.Session()
    session.headers.update({"User-Agent": "YilianSense-Capture-Test/1.0"})
    stats = Stats()
    stats.start()
    consecutive_failures = 0
    print(f"抓拍地址：{capture_url}")
    print("窗口按键：s 保存，q 或 Esc 退出。Ctrl+C 也可安全停止。")

    try:
        while args.max_frames == 0 or stats.successes < args.max_frames:
            cycle_started = time.monotonic()
            stats.attempts += 1
            try:
                request_started = time.perf_counter()
                response = session.get(
                    capture_url,
                    timeout=(args.connect_timeout, args.read_timeout),
                    headers={"Accept": "image/jpeg"},
                )
                latency_ms = (time.perf_counter() - request_started) * 1000.0
                response.raise_for_status()

                content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                if content_type != "image/jpeg":
                    raise ValueError(f"Content-Type 不是 image/jpeg，而是 {content_type or '缺失'}")
                encoded = np.frombuffer(response.content, dtype=np.uint8)
                frame = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
                if frame is None:
                    raise ValueError("JPEG 解码失败")

                stats.successes += 1
                stats.total_latency_ms += latency_ms
                consecutive_failures = 0
                height, width = frame.shape[:2]
                print(
                    f"[{stats.successes:06d}] {width}x{height}，{len(response.content)} B，"
                    f"HTTP+接收={latency_ms:.1f} ms，累计成功率={stats.success_rate:.2f}%"
                )

                should_save = args.save_every > 0 and stats.successes % args.save_every == 0
                key = -1
                if not args.headless:
                    overlay = frame.copy()
                    cv2.putText(
                        overlay,
                        f"{latency_ms:.1f} ms | s: save | q: quit",
                        (10, 25),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.6,
                        (0, 255, 0),
                        2,
                        cv2.LINE_AA,
                    )
                    cv2.imshow("YilianSense ESP32-CAM", overlay)
                    key = cv2.waitKey(1) & 0xFF
                    should_save = should_save or key == ord("s")
                if should_save:
                    saved = save_frame(frame, args.save_dir, stats.successes)
                    print(f"  已保存：{saved.resolve()}")
                if key in (ord("q"), 27):
                    break

            except (requests.RequestException, ValueError, OSError) as exc:
                stats.failures += 1
                consecutive_failures += 1
                backoff = min(args.retry_max, 0.5 * (2 ** min(consecutive_failures - 1, 5)))
                print(
                    f"请求失败（连续 {consecutive_failures} 次）：{exc}；{backoff:.1f} s 后重试",
                    file=sys.stderr,
                )
                time.sleep(backoff)

            elapsed = time.monotonic() - cycle_started
            if elapsed < args.interval:
                time.sleep(args.interval - elapsed)
    except KeyboardInterrupt:
        print("\n收到 Ctrl+C，正在退出。")
    finally:
        session.close()
        if not args.headless:
            cv2.destroyAllWindows()
        print_summary(stats)
    return 0 if stats.successes > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

