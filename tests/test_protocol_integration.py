"""Real HTTP + launcher serial-wire integration with an accelerated fake board.

The board model follows capture_session.cpp's command/event contract, sequence
schedule and three-send retry behavior. These tests verify host interoperability;
they are not evidence of a real ESP32, Wi-Fi link or 60-minute hardware run.
"""

from __future__ import annotations

from contextlib import ExitStack, redirect_stdout
from datetime import datetime, timedelta
import http.client
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from PIL import Image

from scripts import launcher
from server.receiver import CaptureServer


class BoardSerial:
    """An in-memory USB endpoint which sends actual loopback HTTP uploads."""

    def __init__(self, clock, *, corrupt_sequence=None, lost_final_ack=False):
        self.clock = clock
        self.corrupt_sequence = corrupt_sequence
        self.lost_final_ack = lost_final_ack
        self.queue = bytearray()
        self.closed = False
        self.running = False
        self.configuration = None
        self.sequence = 1
        self.succeeded = 0
        self.failed = 0
        self.statuses = []
        stream = io.BytesIO()
        Image.new("RGB", (32, 24), "blue").save(stream, format="JPEG")
        self.picture = stream.getvalue()

    def open(self):
        pass

    def close(self):
        self.closed = True

    def flush(self):
        pass

    @property
    def in_waiting(self):
        return len(self.queue)

    def emit(self, event, **values):
        self.queue.extend(json.dumps({"protocol": launcher.PROTOCOL, "event": event,
                                      **values}).encode("ascii") + b"\n")

    def post(self, path, body, sequence=None):
        destination = urlsplit(self.configuration["receiver_url"])
        connection = http.client.HTTPConnection(destination.hostname, destination.port, timeout=3)
        headers = {"X-Session-Token": self.configuration["token"],
                   "X-Device-ID": "fake-board-001",
                   "Content-Type": "application/json" if path == "/hello" else "image/jpeg"}
        if sequence is not None:
            headers["X-Capture-Sequence"] = str(sequence)
        try:
            connection.request("POST", path, body, headers)
            reply = connection.getresponse()
            status = reply.status
            reply.read()
            self.statuses.append((path, sequence, status))
            return status
        finally:
            connection.close()

    def write(self, data):
        command = json.loads(data)
        if command["command"] == "hello":
            self.emit("ready", firmware="0.1.0", device_id="fake-board-001", camera_ready=True)
        elif command["command"] == "configure":
            self.configuration = command
            self.planned = command["duration_seconds"] // command["interval_seconds"]
            self.emit("configured", planned=self.planned)
            status = self.post("/hello", json.dumps({
                "device_id": "fake-board-001", "firmware": "0.1.0", "planned": self.planned,
                "duration_seconds": command["duration_seconds"],
                "interval_seconds": command["interval_seconds"],
            }).encode("ascii"))
            self.emit("reachable" if 200 <= status < 300 else "error")
        elif command["command"] == "start":
            self.running = True
            self.emit("started", planned=self.planned,
                      duration_seconds=self.configuration["duration_seconds"],
                      interval_seconds=self.configuration["interval_seconds"])
        elif command["command"] == "stop":
            self.running = False
            self.emit("stopped", planned=getattr(self, "planned", 0),
                      succeeded=self.succeeded, failed=self.failed)
        return len(data)

    def read(self, size):
        if not self.queue and self.running:
            if self.sequence <= self.planned:
                self.clock.now = self.sequence * self.configuration["interval_seconds"] + 0.05
                body = (b"\xff\xd8corrupt\xff\xd9" if self.sequence == self.corrupt_sequence
                        else self.picture)
                status = self.post("/capture", body, self.sequence)
                if self.sequence == 1 and 200 <= status < 300:
                    # Simulate losing the first ACK while retaining the exact
                    # JPEG and sequence: receiver must return 200 for its retry.
                    status = self.post("/capture", body, self.sequence)
                if self.lost_final_ack and self.sequence == self.planned:
                    for _ in range(2):
                        self.post("/capture", body, self.sequence)
                    success = False
                else:
                    success = 200 <= status < 300
                if success:
                    self.succeeded += 1
                else:
                    self.failed += 1
                self.emit("captured" if success else "failed", sequence=self.sequence,
                          index=self.sequence, http_status=status, bytes=len(body))
                self.sequence += 1
            else:
                self.clock.now = max(self.clock.now, self.configuration["duration_seconds"] + 0.05)
                self.emit("complete", planned=self.planned, succeeded=self.succeeded, failed=self.failed)
                self.running = False
        result = bytes(self.queue[:size])
        del self.queue[:size]
        return result


class ProtocolIntegrationTests(unittest.TestCase):
    def test_first_time_wizard_guides_buttons_then_confirms_and_saves_real_http_images(self):
        # The external tool processes, physical USB link and user input are
        # simulated. Setup/build, button guidance, reconnect handshake,
        # credentials validation, start confirmation and receiver stay real.
        from test_upload import stage_artifacts

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "首次使用 项目"
            root.mkdir()
            clock = SimpleNamespace(now=0.0)
            board = BoardSerial(clock)
            bridge = SimpleNamespace(device="FAKE-USB", vid=0x0843, pid=0x5740,
                                     description="Simulated USB serial device")
            args = SimpleNamespace(duration=8, interval=4, bind=None, port=None,
                                   build=False, check=False, skip_upload=False)
            timeline = []
            commands = []
            entered = []
            fictional_ssid = "FictionalPhone"
            fictional_password = "fictional-password"

            def tool(command, **options):
                commands.append(command)
                self.assertEqual(root, options["cwd"])
                if len(commands) == 1:
                    self.assertEqual(command, [launcher.sys.executable, "-m", "platformio",
                                               "run", "-e", "esp32cam"])
                    self.assertEqual([], entered)
                    timeline.append("compile")
                    stage_artifacts(root)
                elif len(commands) == 2:
                    self.assertEqual(["boot"], entered)
                    self.assertFalse(board.running)
                    self.assertIn("write_flash", command)
                    self.assertIn("--no-stub", command)
                    for flag in ("--before", "--after"):
                        self.assertEqual("no_reset", command[command.index(flag) + 1])
                    self.assertEqual("FAKE-USB", command[command.index("--port") + 1])
                    timeline.append("flash")
                else:
                    self.fail("Unexpected extra build or flashing process")
                return 0

            def enter(prompt):
                stage = ("boot", "reset", "ssid", "capture")[len(entered)]
                if stage == "boot":
                    self.assertEqual(["compile"], timeline)
                elif stage == "reset":
                    self.assertEqual(["compile", "boot", "flash"], timeline)
                elif stage == "ssid":
                    self.assertIsNone(board.configuration)
                elif stage == "capture":
                    self.assertEqual(2, board.planned)
                    self.assertIn(("/hello", None, 200), board.statuses)
                    self.assertFalse(board.running)
                    self.assertEqual([], list((root / "captures").rglob("*.jpg")))
                    self.assertIn("password_hidden", timeline)
                entered.append(stage)
                timeline.append(stage)
                return fictional_ssid if stage == "ssid" else ""

            def hidden_password(prompt):
                self.assertEqual(["boot", "reset", "ssid"], entered)
                timeline.append("password_hidden")
                return fictional_password

            with ExitStack() as patches:
                patches.enter_context(patch("server.receiver.CaptureServer", side_effect=lambda *args, **kwargs:
                    CaptureServer(*args, **kwargs, clock=lambda: datetime(2026, 11, 26, 10) + timedelta(seconds=clock.now))))
                # Bind only loopback; no real hotspot interface is required.
                patches.enter_context(patch.object(launcher, "select_address", return_value="127.0.0.1"))
                patches.enter_context(patch.object(launcher.list_ports, "comports", return_value=[bridge]))
                patches.enter_context(patch.object(launcher.serial, "Serial", return_value=board))
                patches.enter_context(patch.object(launcher.subprocess, "call", side_effect=tool))
                patches.enter_context(patch.object(launcher.sys.stdin, "isatty", return_value=True))
                patches.enter_context(patch("builtins.input", side_effect=enter))
                patches.enter_context(patch.object(launcher.getpass, "getpass", side_effect=hidden_password))
                patches.enter_context(patch.object(launcher.time, "monotonic", lambda: clock.now))
                output = patches.enter_context(redirect_stdout(io.StringIO()))
                result = launcher.run(args, root)

            self.assertEqual(0, result)
            self.assertEqual(["compile", "boot", "flash", "reset", "ssid",
                              "password_hidden", "capture"], timeline)
            self.assertEqual(["boot", "reset", "ssid", "capture"], entered)
            self.assertEqual(2, len(commands))
            self.assertTrue(board.closed)
            self.assertFalse(board.running)
            pictures = sorted((root / "captures").rglob("*.jpg"))
            self.assertEqual(["capture_10-00_01.jpg", "capture_10-00_02.jpg"], [p.name for p in pictures])
            for picture in pictures:
                with Image.open(picture) as image:
                    image.load()
                    self.assertEqual((32, 24), image.size)
            reports = list((root / "captures" / "reports").glob("*.json"))
            self.assertEqual(1, len(reports))
            report = json.loads(reports[0].read_text("utf-8"))
            self.assertTrue(report["passed"])
            self.assertEqual((2, 2), (report["planned"], report["received"]))
            self.assertGreaterEqual(report["elapsed_seconds"], 8)
            for secret in (fictional_password, board.configuration["token"]):
                self.assertNotIn(secret, output.getvalue() + json.dumps(report))

    def simulate(self, root, duration, interval, **board_options):
        clock = SimpleNamespace(now=0.0)
        board = BoardSerial(clock, **board_options)
        args = SimpleNamespace(duration=duration, interval=interval, bind=None, port=None,
                               build=False, check=False, skip_upload=True)
        with ExitStack() as patches:
            patches.enter_context(patch("server.receiver.CaptureServer", side_effect=lambda *args, **kwargs:
                CaptureServer(*args, **kwargs, clock=lambda: datetime(2026, 11, 26, 10) + timedelta(seconds=clock.now))))
            patches.enter_context(patch.object(launcher, "select_address", return_value="127.0.0.1"))
            patches.enter_context(patch.object(launcher, "select_port", return_value="FAKE-USB"))
            patches.enter_context(patch.object(launcher, "confirm_capture", return_value=True))
            patches.enter_context(patch.object(launcher, "credentials",
                                              return_value=("FictionalPhone", "fictional-password")))
            patches.enter_context(patch.object(launcher.serial, "Serial", return_value=board))
            patches.enter_context(patch.object(launcher.time, "monotonic", lambda: clock.now))
            output = patches.enter_context(redirect_stdout(io.StringIO()))
            result = launcher.run(args, root)
        reports = list((root / "captures" / "reports").glob("*.json"))
        self.assertEqual(1, len(reports))
        report = json.loads(reports[0].read_text("utf-8"))
        self.assertTrue(board.closed)
        return result, report, board, output.getvalue()

    def test_one_hour_default_real_http_and_serial_framing_store_exactly_fifteen(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result, report, board, output = self.simulate(root, 3600, 240)
            self.assertEqual(0, result)
            self.assertEqual((15, 15, True), (report["planned"], report["received"], report["passed"]))
            self.assertGreaterEqual(report["elapsed_seconds"], 3600)
            files = sorted((root / "captures").rglob("*.jpg"))
            self.assertEqual(15, len(files))
            self.assertEqual("capture_10-04_01.jpg", files[0].name)
            self.assertEqual("capture_11-00_01.jpg", files[-1].name)
            for picture in files:
                with Image.open(picture) as image:
                    image.load()
                    self.assertEqual((32, 24), image.size)
            self.assertIn(("/capture", 1, 201), board.statuses)
            self.assertIn(("/capture", 1, 200), board.statuses)
            for secret in ("FictionalPhone", "fictional-password", board.configuration["token"]):
                self.assertNotIn(secret, output + json.dumps(report))

    def test_thirty_minute_override_matches_host_receiver_and_device_counts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result, report, board, _ = self.simulate(root, 1800, 30)
            self.assertEqual(0, result)
            self.assertEqual((60, 60, 60), (report["planned"], report["received"], board.succeeded))
            self.assertEqual(60, len(list((root / "captures").rglob("*.jpg"))))
            self.assertGreaterEqual(report["elapsed_seconds"], 1800)

    def test_non_divisible_duration_waits_for_full_duration_after_last_image(self):
        with tempfile.TemporaryDirectory() as directory:
            result, report, board, _ = self.simulate(Path(directory), 1800, 240)
            self.assertEqual(0, result)
            self.assertEqual((7, 7, 7), (report["planned"], report["received"], board.succeeded))
            self.assertGreaterEqual(report["elapsed_seconds"], 1800)

    def test_invalid_image_is_rejected_and_cannot_pass_device_or_host_count(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result, report, board, _ = self.simulate(root, 3600, 240, corrupt_sequence=7)
            self.assertEqual(1, result)
            self.assertEqual((14, 14, 1), (report["received"], board.succeeded, board.failed))
            self.assertFalse(report["passed"])
            self.assertIn(("/capture", 7, 400), board.statuses)
            self.assertEqual(14, len(list((root / "captures").rglob("*.jpg"))))

    def test_saved_final_image_with_all_acks_lost_remains_failed_acceptance(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result, report, board, _ = self.simulate(root, 3600, 240, lost_final_ack=True)
            self.assertEqual(1, result)
            self.assertEqual((15, 14, 1), (report["received"], board.succeeded, board.failed))
            self.assertFalse(report["passed"])
            self.assertEqual(15, len(list((root / "captures").rglob("*.jpg"))))


if __name__ == "__main__":
    unittest.main()
