"""Portable host tests: fake USB/LAN/builds and a virtual one-hour clock only."""
from __future__ import annotations

from collections import deque
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import getpass
import io
import json
from pathlib import Path
import socket
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import run as entry
from scripts import launcher


def arguments(**changes):
    values = dict(duration=3600, interval=240, port=None, bind=None,
                  check=False, build=False, skip_upload=False)
    values.update(changes)
    return SimpleNamespace(**values)


def wire_event(name, **fields):
    return json.dumps(dict(protocol=launcher.PROTOCOL, event=name, **fields)).encode() + b"\n"


class BootstrapTests(unittest.TestCase):
    def test_default_schedule_is_one_hour_one_frame_every_twenty_seconds(self):
        args = entry.parser().parse_args([])
        self.assertEqual((args.duration, args.interval), (3600, 20))
        self.assertEqual(args.duration // args.interval, 180)

    def test_outside_environment_creates_local_venv_and_relaunches(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(entry, "ROOT", root), patch.object(entry.sys, "prefix", str(root / "outer")), \
                    patch.object(entry.sys, "argv", ["run.py", "--check"]), \
                    patch.object(entry.venv, "create") as create, \
                    patch.object(entry.subprocess, "call", return_value=7) as call, redirect_stdout(io.StringIO()):
                self.assertEqual(entry.bootstrap(), 7)
            create.assert_called_once_with(root / ".venv", with_pip=True)
            command = call.call_args.args[0]
            self.assertEqual(Path(command[0]).parent.parent, root / ".venv")
            self.assertEqual(command[1:], [str(root / "run.py"), "--check"])
            self.assertEqual(call.call_args.kwargs["cwd"], root)

    def test_matching_pins_do_not_run_pip(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "requirements.txt").write_text("# fixed pins\npyserial==3.5\npsutil==7.0.0\n", encoding="utf-8")
            with patch.object(entry, "ROOT", root), patch.object(entry.sys, "prefix", str(root / ".venv")), \
                    patch.object(entry.metadata, "version", side_effect=lambda name: {"pyserial": "3.5", "psutil": "7.0.0"}[name]), \
                    patch.object(entry.subprocess, "call") as call:
                self.assertIsNone(entry.bootstrap())
            call.assert_not_called()

    def test_missing_dependency_installs_inside_environment_in_isolated_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "requirements.txt").write_text("pyserial==3.5\n", encoding="utf-8")
            with patch.object(entry, "ROOT", root), patch.object(entry.sys, "prefix", str(root / ".venv")), \
                    patch.object(entry.metadata, "version", side_effect=entry.metadata.PackageNotFoundError("pyserial")), \
                    patch.object(entry.subprocess, "call", return_value=0) as call, redirect_stdout(io.StringIO()):
                self.assertIsNone(entry.bootstrap())
            command = call.call_args.args[0]
            self.assertEqual(command[:6], [entry.sys.executable, "-m", "pip", "--isolated", "install", "-r"])
            self.assertEqual(command[6], str(root / "requirements.txt"))

    def test_failed_dependency_install_has_actionable_error(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "requirements.txt").write_text("pyserial==3.5\n", encoding="utf-8")
            with patch.object(entry, "ROOT", root), patch.object(entry.sys, "prefix", str(root / ".venv")), \
                    patch.object(entry.metadata, "version", return_value="0.0"), \
                    patch.object(entry.subprocess, "call", return_value=1), redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(RuntimeError, "依赖安装失败"):
                    entry.bootstrap()

    def test_unsupported_python_and_invalid_schedule_stop_before_work(self):
        with patch.object(entry.sys, "version_info", (3, 14)), self.assertRaises(RuntimeError):
            entry.bootstrap()
        for values in (["--interval", "0"], ["--duration", "100", "--interval", "240"],
                       ["--duration", "86401"], ["--duration", "3600", "--interval", "2"]):
            with self.subTest(values=values), patch.object(entry.sys, "argv", ["run.py", *values]), \
                    patch.object(entry, "bootstrap") as bootstrap, redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    entry.main()
                bootstrap.assert_not_called()


class DiscoveryAndCredentialsTests(unittest.TestCase):
    def test_network_candidates_exclude_down_public_loopback_and_ipv6(self):
        address = lambda value, family=socket.AF_INET: SimpleNamespace(address=value, family=family)
        interfaces = {"wifi": [address("192.168.43.2"), address("2001:db8::1", socket.AF_INET6)],
                      "ethernet": [address("10.1.2.3")], "loopback": [address("127.0.0.1")],
                      "public": [address("8.8.8.8")], "vpn": [address("10.8.0.2")]}
        stats = {name: SimpleNamespace(isup=name != "ethernet") for name in interfaces}
        with patch.object(launcher.psutil, "net_if_addrs", return_value=interfaces), \
                patch.object(launcher.psutil, "net_if_stats", return_value=stats):
            self.assertEqual(launcher.network_candidates(), [("vpn", "10.8.0.2"), ("wifi", "192.168.43.2")])

    def test_explicit_address_must_belong_to_enabled_local_interface(self):
        with patch.object(launcher, "network_candidates", return_value=[("wifi", "192.168.43.2")]):
            self.assertEqual(launcher.select_address(None), "192.168.43.2")
            self.assertEqual(launcher.select_address("192.168.43.2"), "192.168.43.2")
            for address in ("192.168.43.3", "0.0.0.0", "127.0.0.1", "8.8.8.8", "not-an-ip"):
                with self.subTest(address=address), self.assertRaises(RuntimeError):
                    launcher.select_address(address)

    def test_multiple_adapters_require_choice_and_invalid_choice_reprompts(self):
        candidates = [("wifi-one", "10.0.0.2"), ("wifi-two", "192.168.43.2")]
        with patch.object(launcher, "network_candidates", return_value=candidates), \
                patch.object(launcher.sys.stdin, "isatty", return_value=True), \
                patch("builtins.input", side_effect=["0", "nonsense", "2"]), redirect_stdout(io.StringIO()):
            self.assertEqual(launcher.select_address(None), "192.168.43.2")
        with patch.object(launcher, "network_candidates", return_value=candidates), \
                patch.object(launcher.sys.stdin, "isatty", return_value=False), self.assertRaises(RuntimeError):
            launcher.select_address(None)

    def test_serial_discovery_does_not_open_bluetooth_ports(self):
        bluetooth = SimpleNamespace(device="COM3", description="Bluetooth serial", vid=None, pid=None)
        bridge = SimpleNamespace(device="COM11", description="USB Serial", vid=0x1A86, pid=0x7523)
        with patch.object(launcher.list_ports, "comports", return_value=[bluetooth, bridge]), \
                patch.object(launcher.serial, "Serial") as serial:
            self.assertEqual(launcher.select_port(None), "COM11")
            serial.assert_not_called()
        with patch.object(launcher.list_ports, "comports", return_value=[bluetooth]), \
                self.assertRaisesRegex(RuntimeError, "USB"):
            launcher.select_port(None)
        with patch.object(launcher.list_ports, "comports", return_value=[]), self.assertRaises(RuntimeError):
            launcher.select_port("COM11")

    def test_generic_usb_bridge_is_a_candidate_but_still_needs_firmware_handshake(self):
        bridge = SimpleNamespace(device="COM11", description="USB Serial Device", vid=0x0843, pid=0x5740)
        with patch.object(launcher.list_ports, "comports", return_value=[bridge]), \
                patch.object(launcher.serial, "Serial") as serial:
            self.assertEqual(launcher.select_port(None), "COM11")
            serial.assert_not_called()

    def test_multiple_usb_bridges_require_user_choice(self):
        bridges = [SimpleNamespace(device=f"COM{number}", description="CH340", vid=0x1A86, pid=0x7523)
                   for number in (11, 12)]
        with patch.object(launcher.list_ports, "comports", return_value=bridges), \
                patch.object(launcher.sys.stdin, "isatty", return_value=True), \
                patch("builtins.input", return_value="2"), redirect_stdout(io.StringIO()):
            self.assertEqual(launcher.select_port(None), "COM12")

    def test_noninteractive_and_failed_hidden_password_never_fall_back_to_echo(self):
        with patch.object(launcher.sys.stdin, "isatty", return_value=False), \
                patch("builtins.input") as plain, patch.object(launcher.getpass, "getpass") as hidden:
            with self.assertRaises(RuntimeError):
                launcher.credentials()
            plain.assert_not_called()
            hidden.assert_not_called()
        with patch.object(launcher.sys.stdin, "isatty", return_value=True), \
                patch("builtins.input", return_value="FictionalHotspot"), \
                patch.object(launcher.getpass, "getpass", side_effect=getpass.GetPassWarning("no hidden input")):
            with self.assertRaisesRegex(RuntimeError, "隐藏密码"):
                launcher.credentials()

    def test_credential_validation_and_valid_values(self):
        for ssid, password in (("", "dummy-password"), ("a" * 33, "dummy-password"),
                               ("hot\nspot", "dummy-password"), ("spot", "short"),
                               ("spot", "密码不能明文123456"), ("spot", "x" * 64)):
            with self.subTest(ssid=ssid), patch.object(launcher.sys.stdin, "isatty", return_value=True), \
                    patch("builtins.input", return_value=ssid), \
                    patch.object(launcher.getpass, "getpass", return_value=password), self.assertRaises(ValueError):
                launcher.credentials()
        with patch.object(launcher.sys.stdin, "isatty", return_value=True), \
                patch("builtins.input", return_value=" Fictional热点 "), \
                patch.object(launcher.getpass, "getpass", return_value=" dummy-password "):
            self.assertEqual(launcher.credentials(), (" Fictional热点 ", " dummy-password "))


class FakeSerial:
    def __init__(self, chunks=()):
        self.chunks = deque(chunks)
        self.write = Mock()
        self.flush = Mock()
        self.close = Mock()

    @property
    def in_waiting(self):
        return len(self.chunks[0]) if self.chunks else 0

    def read(self, size):
        if not self.chunks:
            return b""
        data = self.chunks.popleft()
        if len(data) > size:
            self.chunks.appendleft(data[size:])
        return data[:size]


class DeviceProtocolTests(unittest.TestCase):
    def device(self, *chunks):
        device = launcher.Device.__new__(launcher.Device)
        device.serial = FakeSerial(chunks)
        device.buffer = bytearray()
        return device

    def test_partial_json_and_coalesced_events_are_preserved(self):
        data = wire_event("ready", firmware="0.1.0")
        device = self.device(b"ROM boot message\n" + data[:12], data[12:] + wire_event("configured"))
        self.assertIsNone(device.event())
        self.assertEqual(device.event()["event"], "ready")
        self.assertEqual(device.event()["event"], "configured")
        self.assertIsNone(device.event())

    def test_invalid_json_protocol_and_shapes_are_ignored(self):
        device = self.device(b"\xff\nnot-json\n[]\nnull\n" +
                             b'{"protocol":"other","event":"ready"}\n' + wire_event("ready"))
        self.assertEqual(device.event()["event"], "ready")

    def test_overlong_input_is_bounded_and_later_event_recovers(self):
        device = self.device(b"x" * 17000, b"\n" + wire_event("ready"))
        event = None
        for _ in range(8):
            event = device.event()
            self.assertLessEqual(len(device.buffer), 16384)
            if event:
                break
        self.assertEqual(event["event"], "ready")

    def test_error_event_is_sanitized_and_not_logged_verbatim(self):
        device = self.device(wire_event("error", detail="fictional-secret-do-not-log"))
        with self.assertRaises(RuntimeError) as error:
            device.wait("configured", 1)
        self.assertNotIn("fictional-secret", str(error.exception))

    def test_wait_timeout_and_serial_open_failure_have_useful_errors(self):
        device = self.device()
        with patch.object(launcher.time, "monotonic", side_effect=[0, 0, 2]):
            with self.assertRaisesRegex(RuntimeError, "RESET"):
                device.wait("ready", 1)
        with patch.object(launcher.serial, "Serial", side_effect=launcher.serial.SerialException("busy")):
            with self.assertRaisesRegex(RuntimeError, "串口"):
                launcher.Device("COM-DUMMY")

    def test_send_transports_unicode_json_without_stdout_and_close_always_closes(self):
        device = self.device()
        with redirect_stdout(io.StringIO()) as output:
            device.send("configure", ssid="虚构热点", password="dummy-secret")
        sent = device.serial.write.call_args.args[0]
        self.assertEqual(json.loads(sent), dict(command="configure", ssid="虚构热点", password="dummy-secret"))
        self.assertTrue(sent.endswith(b"\n"))
        self.assertEqual(output.getvalue(), "")
        device.serial.write.side_effect = OSError("unplugged")
        # An unplugged board must not crash shutdown; the link is just marked lost.
        device.close()
        self.assertTrue(device.lost)
        device.serial.close.assert_called_once()


class VirtualClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now


class CaptureRunTests(unittest.TestCase):
    def simulate(self, root, *, mode="success", receiver_ready=True, firmware="0.1.0",
                 startup_delay=0, failure_events=None):
        clock = VirtualClock()
        failure_events = failure_events or {}
        state = SimpleNamespace(server=None, device=None, clock=clock, waits=[])

        class FakeReceiver:
            def __init__(self, directory, **kwargs):
                self.directory, self.options = directory, kwargs
                self.port, self.received_count = 8765, 0
                self.last_error = None
                self.ready_event = SimpleNamespace(wait=Mock(return_value=receiver_ready))
                self.closed = False
                state.server = self

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.closed = True

        class FakeDevice:
            def __init__(self, port):
                self.port, self.commands, self.index, self.closed = port, [], 0, False
                self.serial = SimpleNamespace(close=self.close)
                state.device = self

            def send(self, command, **fields):
                self.commands.append((command, fields))

            def wait(self, event, timeout, **kwargs):
                state.waits.append((event, timeout))
                if event == "ready":
                    return dict(protocol=launcher.PROTOCOL, event="ready", firmware=firmware)
                if event == "started":
                    clock.now += startup_delay
                return dict(protocol=launcher.PROTOCOL, event=event)

            def event(self):
                self.index += 1
                if mode == "timeout":
                    clock.now += 1200
                    return None
                if mode == "restart" and self.index == 3:
                    # Board rebooted on its own power: new receiver session.
                    state.server.received_count = 0
                    return dict(protocol=launcher.PROTOCOL, event="ready", firmware="0.1.0")
                clock.now += 240 if mode != "early" else 1
                if not ((mode == "missing" and self.index == 7) or self.index in failure_events):
                    state.server.received_count += 1
                if (state.server.received_count == 15 if mode == "restart" else self.index == 15):
                    return dict(protocol=launcher.PROTOCOL, event="complete", succeeded=15 - len(failure_events),
                                failed=len(failure_events), planned=15, elapsed_ms=int(clock.now * 1000))
                if self.index in failure_events:
                    return dict(protocol=launcher.PROTOCOL, event="failed", **failure_events[self.index])
                return None

            def close(self):
                self.closed = True

        patches = ExitStack()
        self.addCleanup(patches.close)
        patches.enter_context(patch.object(launcher, "select_address", return_value="192.168.43.2"))
        patches.enter_context(patch.object(launcher, "select_port", return_value="COM-DUMMY"))
        patches.enter_context(patch.object(launcher, "build", return_value=None))
        patches.enter_context(patch.object(launcher, "Device", FakeDevice))
        patches.enter_context(patch.object(launcher, "confirm_capture", return_value=True))
        patches.enter_context(patch.object(launcher, "credentials", return_value=("FictionalHotspot", "dummy-secret-password")))
        patches.enter_context(patch.object(launcher.time, "monotonic", clock.monotonic))
        patches.enter_context(patch.object(launcher.secrets, "token_hex", side_effect=lambda size: "a" * (size * 2)))
        patches.enter_context(patch("server.receiver.CaptureServer", FakeReceiver))
        state.output = patches.enter_context(redirect_stdout(io.StringIO()))
        return state

    def report(self, root):
        reports = list((root / "captures" / "reports").glob("*.json"))
        self.assertEqual(len(reports), 1)
        return json.loads(reports[0].read_text("utf-8"))

    def test_default_one_hour_fifteen_images_passes_and_report_has_no_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = self.simulate(root)
            self.assertEqual(launcher.run(arguments(), root), 0)
            report = self.report(root)
            self.assertEqual((report["planned"], report["received"], report["elapsed_seconds"]), (15, 15, 3600))
            self.assertTrue(report["passed"])
            serialized = json.dumps(report) + state.output.getvalue()
            for secret in ("FictionalHotspot", "dummy-secret-password", "a" * 64):
                self.assertNotIn(secret, serialized)
            self.assertTrue(state.device.closed)
            self.assertTrue(state.server.closed)
            self.assertEqual([command for command, _ in state.device.commands], ["configure", "start"])
            configure = state.device.commands[0][1]
            self.assertEqual(configure["receiver_url"], "http://192.168.43.2:8765")
            self.assertEqual((configure["duration_seconds"], configure["interval_seconds"]), (3600, 240))

    def test_missing_image_rejects_device_success_claim(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = self.simulate(root, mode="missing")
            self.assertEqual(launcher.run(arguments(), root), 1)
            report = self.report(root)
            self.assertEqual(report["received"], 14)
            self.assertFalse(report["passed"])
            self.assertTrue(state.device.closed)

    def test_camera_startup_preflight_time_is_excluded_from_capture_elapsed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = self.simulate(root, startup_delay=20)
            self.assertEqual(launcher.run(arguments(), root), 0)
            self.assertEqual(state.clock.now, 3620)
            report = self.report(root)
            self.assertEqual(report["elapsed_seconds"], 3600)
            self.assertEqual((report["received"], report["passed"]), (15, True))
            self.assertIn(("started", 30), state.waits)

    def test_failure_diagnostics_keep_only_typed_fields_and_known_codes(self):
        secret = "fictional-private-value-must-never-appear"
        failure_events = {
            7: {"index": secret, "http_status": {"secret": secret}, "bytes": secret,
                "code": "unknown-code-" + secret, "password": secret, "token": secret,
                "detail": {"nested": secret}},
            8: {"index": 8, "http_status": 503, "bytes": 1024, "code": "upload_failed",
                "password": secret},
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = self.simulate(root, failure_events=failure_events)
            self.assertEqual(launcher.run(arguments(), root), 1)
            report = self.report(root)
            self.assertFalse(report["passed"])
            self.assertEqual(report["received"], 13)
            self.assertEqual(report["failures"], [
                {"index": None, "http_status": None, "code": "unknown", "bytes": None},
                {"index": 8, "http_status": 503, "code": "upload_failed", "bytes": 1024},
            ])
            output_and_report = state.output.getvalue() + json.dumps(report)
            self.assertNotIn(secret, output_and_report)
            self.assertNotIn("unknown-code-", output_and_report)
            self.assertIn("upload_failed", state.output.getvalue())

    def test_early_completion_is_not_an_hour_long_acceptance_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.simulate(root, mode="early")
            self.assertEqual(launcher.run(arguments(), root), 1)
            self.assertFalse(self.report(root)["passed"])

    def test_restart_auto_resumes_and_still_completes_the_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = self.simulate(root, mode="restart")
            self.assertEqual(launcher.run(arguments(), root), 0)
            self.assertIn("自动续拍", state.output.getvalue())
            report = self.report(root)
            self.assertEqual((report["planned"], report["received"], report["passed"]), (15, 15, True))
            self.assertTrue(state.device.closed)
            self.assertTrue(state.server.closed)

    def test_no_completion_times_out_as_failed_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = self.simulate(root, mode="timeout")
            self.assertEqual(launcher.run(arguments(), root), 1)
            self.assertFalse(self.report(root)["passed"])
            self.assertTrue(state.device.closed)

    def test_wrong_firmware_or_failed_lan_preflight_does_not_start_capture(self):
        for firmware, receiver_ready in (("older", True), ("0.1.0", False)):
            with self.subTest(firmware=firmware, receiver_ready=receiver_ready), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                state = self.simulate(root, firmware=firmware, receiver_ready=receiver_ready)
                with self.assertRaises(RuntimeError):
                    launcher.run(arguments(), root)
                self.assertNotIn("start", [command for command, _ in state.device.commands])
                self.assertTrue(state.device.closed)

    def test_check_and_build_modes_do_not_request_credentials_or_open_serial(self):
        with patch.object(launcher, "select_address", return_value="192.168.43.2"), \
                patch.object(launcher, "select_port", return_value="COM-DUMMY"), \
                patch.object(launcher, "build") as build, patch.object(launcher, "Device") as device, \
                patch.object(launcher, "credentials") as credentials, redirect_stdout(io.StringIO()):
            self.assertEqual(launcher.run(arguments(check=True), Path.cwd()), 0)
            build.assert_not_called()
            self.assertEqual(launcher.run(arguments(build=True), Path.cwd()), 0)
            build.assert_called_once_with(Path.cwd())
            device.assert_not_called()
            credentials.assert_not_called()


if __name__ == "__main__":
    unittest.main()
