"""Novice onboarding and consent boundaries with simulated devices only."""
from __future__ import annotations

from contextlib import ExitStack, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from scripts import launcher


class ConfirmationTests(unittest.TestCase):
    def test_enter_or_yes_continues_and_no_or_quit_cancels(self):
        for answer, expected in (("", True), ("y", True), ("YES", True), (" yes ", True),
                                 ("n", False), ("NO", False), ("q", False)):
            with self.subTest(answer=answer), \
                    patch.object(launcher.sys.stdin, "isatty", return_value=True), \
                    patch("builtins.input", return_value=answer):
                self.assertIs(launcher.confirm_action("Continue?"), expected)

    def test_invalid_answer_reprompts_instead_of_starting(self):
        with patch.object(launcher.sys.stdin, "isatty", return_value=True), \
                patch("builtins.input", side_effect=["maybe", "n"]) as prompt, \
                redirect_stdout(io.StringIO()):
            self.assertFalse(launcher.confirm_action("Continue?"))
        self.assertEqual(2, prompt.call_count)

    def test_noninteractive_input_cannot_silently_confirm_capture(self):
        with patch.object(launcher.sys.stdin, "isatty", return_value=False), \
                patch("builtins.input") as prompt:
            with self.assertRaises(RuntimeError):
                launcher.confirm_capture()
        prompt.assert_not_called()

    def test_cancelled_physical_step_has_explicit_cancel_result(self):
        with patch.object(launcher, "confirm_action", return_value=False):
            with self.assertRaises(launcher.UserCancelled):
                launcher.wait_for_action("Press BOOT and RESET")


class NetworkSelectionTests(unittest.TestCase):
    def test_one_real_wifi_adapter_is_selected_automatically_among_virtual_adapters(self):
        candidates = [("VMware Network Adapter VMnet8", "192.168.72.1"),
                      ("WLAN", "172.20.10.2"),
                      ("vEthernet (WSL)", "172.31.240.1"),
                      ("VPN Wi-Fi", "10.0.0.2")]
        with patch.object(launcher, "network_candidates", return_value=candidates), \
                patch("builtins.input") as prompt, redirect_stdout(io.StringIO()):
            self.assertEqual("172.20.10.2", launcher.select_address(None))
        prompt.assert_not_called()

    def test_two_real_wifi_adapters_require_a_choice_instead_of_guessing(self):
        candidates = [("WLAN", "172.20.10.2"), ("Wi-Fi 2", "192.168.43.2")]
        with patch.object(launcher, "network_candidates", return_value=candidates), \
                patch.object(launcher.sys.stdin, "isatty", return_value=True), \
                patch("builtins.input", return_value="2") as prompt, \
                redirect_stdout(io.StringIO()):
            self.assertEqual("192.168.43.2", launcher.select_address(None))
        prompt.assert_called_once()


class ReconnectionTests(unittest.TestCase):
    def ready_device(self):
        device = Mock()
        device.wait.return_value = {"event": "ready", "protocol": launcher.PROTOCOL,
                                    "firmware": "0.1.0", "camera_ready": True}
        return device

    def test_first_connection_uses_ready_handshake_without_another_prompt(self):
        device = self.ready_device()
        with patch.object(launcher, "Device", return_value=device) as factory, \
                patch.object(launcher, "wait_for_action") as prompt, \
                patch.object(launcher, "select_port") as select, redirect_stdout(io.StringIO()):
            self.assertIs(device, launcher.connect_device("COM-FAKE"))
        factory.assert_called_once_with("COM-FAKE")
        self.assertEqual("ready", device.wait.call_args.args[0])
        self.assertTrue(device.wait.call_args.kwargs["hello"])
        prompt.assert_not_called()
        select.assert_not_called()

    def test_after_reset_timeout_releases_port_and_redetects_replugged_board(self):
        stale = self.ready_device()
        stale.wait.side_effect = RuntimeError("ready timeout")
        working = self.ready_device()
        with patch.object(launcher, "Device", side_effect=[stale, working]) as factory, \
                patch.object(launcher, "wait_for_action") as prompt, \
                patch.object(launcher, "select_port", return_value="COM-NEW") as select, \
                redirect_stdout(io.StringIO()) as output:
            self.assertIs(working, launcher.connect_device("COM-OLD"))
        self.assertEqual([call("COM-OLD"), call("COM-NEW")], factory.call_args_list)
        stale.serial.close.assert_called_once()
        stale.send.assert_not_called()
        stale.close.assert_not_called()
        prompt.assert_called_once()
        select.assert_called_once_with(None)
        self.assertTrue(any(word in output.getvalue() + str(prompt.call_args) for word in ("USB", "重新插")))

    def test_connection_open_error_can_recover_without_a_fake_existing_handle(self):
        working = self.ready_device()
        with patch.object(launcher, "Device", side_effect=[RuntimeError("port not present"), working]), \
                patch.object(launcher, "wait_for_action") as prompt, \
                patch.object(launcher, "select_port", return_value="COM-NEW"), \
                redirect_stdout(io.StringIO()):
            self.assertIs(working, launcher.connect_device("COM-OLD"))
        prompt.assert_called_once()

    def test_cancelling_reconnection_releases_port_without_another_open(self):
        device = self.ready_device()
        device.wait.side_effect = RuntimeError("ready timeout")
        with patch.object(launcher, "Device", return_value=device) as factory, \
                patch.object(launcher, "wait_for_action", side_effect=launcher.UserCancelled), \
                patch.object(launcher, "select_port") as select, \
                redirect_stdout(io.StringIO()):
            with self.assertRaises(launcher.UserCancelled):
                launcher.connect_device("COM-OLD")
        factory.assert_called_once()
        device.serial.close.assert_called_once()
        select.assert_not_called()

    def test_wrong_version_does_not_retry_or_request_hotspot_credentials(self):
        device = self.ready_device()
        device.wait.return_value["firmware"] = "incompatible-test-firmware"
        with patch.object(launcher, "Device", return_value=device) as factory, \
                patch.object(launcher, "wait_for_action") as prompt, \
                patch.object(launcher, "select_port") as select, redirect_stdout(io.StringIO()):
            with self.assertRaises(RuntimeError):
                launcher.connect_device("COM-FAKE")
        factory.assert_called_once()
        device.serial.close.assert_called_once()
        device.send.assert_not_called()
        prompt.assert_not_called()
        select.assert_not_called()

    def test_usb_driver_enumeration_delay_is_waited_out_without_another_manual_step(self):
        with patch.object(launcher, "select_port", side_effect=[RuntimeError("not yet visible"),
                                                               RuntimeError("still installing"),
                                                               "COM-NEW"]) as select, \
                patch.object(launcher.sys.stdin, "isatty", return_value=True), \
                patch.object(launcher.time, "sleep") as sleep, \
                patch.object(launcher, "wait_for_action") as prompt, \
                patch.object(launcher, "Device") as device, \
                patch.object(launcher.subprocess, "call") as process, \
                redirect_stdout(io.StringIO()):
            self.assertEqual("COM-NEW", launcher.find_reconnected_port())
        self.assertEqual([call(None), call(None), call(None)], select.call_args_list)
        self.assertEqual([call(0.5), call(0.5)], sleep.call_args_list)
        prompt.assert_not_called()
        device.assert_not_called()
        process.assert_not_called()

    def test_usb_absent_after_wait_allows_cancel_without_reflashing(self):
        with patch.object(launcher, "select_port", side_effect=RuntimeError("USB absent")) as select, \
                patch.object(launcher.sys.stdin, "isatty", return_value=True), \
                patch.object(launcher.time, "sleep") as sleep, \
                patch.object(launcher, "wait_for_action", side_effect=launcher.UserCancelled) as prompt, \
                patch.object(launcher, "Device") as device, \
                patch.object(launcher.subprocess, "call") as process, \
                redirect_stdout(io.StringIO()):
            with self.assertRaises(launcher.UserCancelled):
                launcher.find_reconnected_port()
        self.assertEqual(16, select.call_count)
        self.assertEqual(15, sleep.call_count)
        prompt.assert_called_once()
        device.assert_not_called()
        process.assert_not_called()

    def test_receiver_reachability_error_gives_safe_same_hotspot_recovery_advice(self):
        secret = "fictional-secret-must-not-reach-user-output"
        wire = json.dumps({"protocol": launcher.PROTOCOL, "event": "error",
                           "code": "receiver_unreachable", "http_status": secret,
                           "detail": {"password": secret}, "token": secret}).encode("ascii") + b"\n"
        device = launcher.Device.__new__(launcher.Device)
        device.serial = SimpleNamespace(in_waiting=len(wire), read=Mock(return_value=wire))
        device.buffer = bytearray()
        with redirect_stdout(io.StringIO()) as output:
            with self.assertRaises(RuntimeError) as error:
                device.wait("reachable", 1)
        message = str(error.exception)
        self.assertIn("同一个手机热点", message)
        self.assertIn("允许Python", message)
        self.assertIn("不需要重新烧录", message)
        self.assertNotIn(secret, message + output.getvalue())


class StartCaptureTests(unittest.TestCase):
    """Exercise real run() + confirmation, with no socket, camera or USB access."""

    def simulate(self, root, answer="", *, tty=True, interrupt=False):
        state = SimpleNamespace(timeline=[], server=None, device=None, clock=0.0)
        arguments = SimpleNamespace(duration=8, interval=4, port=None, bind=None,
                                    check=False, build=False, skip_upload=False)

        class Receiver:
            def __init__(self, output_dir, **options):
                self.output_dir = output_dir
                self.options = options
                self.port = 12345
                self.received_count = 0
                self.last_error = None
                self.ready_event = SimpleNamespace(wait=Mock(return_value=True))
                self.closed = False
                state.server = self

            def __enter__(self):
                state.timeline.append("receiver_started")
                return self

            def __exit__(self, *error):
                self.closed = True
                state.timeline.append("receiver_closed")

        class Device:
            def __init__(self):
                self.commands = []
                self.events_read = 0
                self.closed = False
                state.device = self

            def send(self, command, **fields):
                self.commands.append(command)
                state.timeline.append(command)

            def wait(self, event, timeout, **options):
                state.timeline.append("wait:" + event)
                return {"event": event, "firmware": "0.1.0", "camera_ready": True}

            def event(self):
                self.events_read += 1
                state.clock += 4
                state.server.received_count += 1
                if self.events_read == 2:
                    return {"event": "complete", "planned": 2, "succeeded": 2, "failed": 0}
                return {"event": "captured", "index": 1}

            def close(self):
                self.closed = True
                state.timeline.append("device_closed")

        device = Device()

        def confirm(message):
            # The user must see a working network preflight before consenting.
            self.assertIn("wait:reachable", state.timeline)
            self.assertNotIn("start", device.commands)
            self.assertEqual(0, device.events_read)
            self.assertEqual([], list(root.rglob("*.jpg")))
            state.timeline.append("confirmation")
            if interrupt:
                raise KeyboardInterrupt
            return answer

        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(launcher, "select_address", return_value="192.168.43.2"))
        stack.enter_context(patch.object(launcher, "select_port", return_value="COM-FAKE"))
        stack.enter_context(patch.object(launcher, "build", return_value="COM-AFTER-FLASH"))
        connection = stack.enter_context(patch.object(launcher, "connect_device", return_value=device))
        stack.enter_context(patch.object(launcher, "credentials", return_value=("FictionalPhone", "fictional-password")))
        stack.enter_context(patch("server.receiver.CaptureServer", Receiver))
        stack.enter_context(patch.object(launcher.time, "monotonic", lambda: state.clock))
        stack.enter_context(patch.object(launcher.sys.stdin, "isatty", return_value=tty))
        stack.enter_context(patch("builtins.input", side_effect=confirm))
        stack.enter_context(patch.object(launcher.serial, "Serial", side_effect=AssertionError("Actual USB forbidden")))
        state.output = stack.enter_context(redirect_stdout(io.StringIO()))
        state.args = arguments
        state.connection = connection
        return state

    def test_confirmed_capture_uses_port_returned_by_flash_and_starts_after_consent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = self.simulate(root)
            self.assertEqual(0, launcher.run(state.args, root))
            state.connection.assert_called_once_with("COM-AFTER-FLASH")
            self.assertLess(state.timeline.index("confirmation"), state.timeline.index("start"))
            self.assertEqual(2, state.device.events_read)
            self.assertTrue(state.device.closed)
            self.assertTrue(state.server.closed)
            reports = list((root / "captures" / "reports").glob("*.json"))
            self.assertEqual(1, len(reports))
            report = json.loads(reports[0].read_text("utf-8"))
            self.assertTrue(report["passed"])
            self.assertEqual(2, report["received"])
            for secret in ("FictionalPhone", "fictional-password", state.server.options["token"]):
                self.assertNotIn(secret, state.output.getvalue() + json.dumps(report))

    def test_declining_capture_does_not_start_read_events_or_save_any_image(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = self.simulate(root, answer="n")
            self.assertEqual(0, launcher.run(state.args, root))
            self.assertEqual(["configure"], state.device.commands)
            self.assertEqual(0, state.device.events_read)
            self.assertTrue(state.device.closed)
            self.assertTrue(state.server.closed)
            self.assertEqual([], list(root.rglob("*.jpg")))
            self.assertEqual([], list(root.rglob("run_*.json")))

    def test_noninteractive_capture_cannot_start_even_after_network_preflight(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = self.simulate(root, tty=False)
            with self.assertRaises(RuntimeError):
                launcher.run(state.args, root)
            self.assertNotIn("start", state.device.commands)
            self.assertEqual(0, state.device.events_read)
            self.assertTrue(state.device.closed)
            self.assertTrue(state.server.closed)

    def test_interrupting_start_confirmation_closes_receiver_and_device(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = self.simulate(root, interrupt=True)
            with self.assertRaises(KeyboardInterrupt):
                launcher.run(state.args, root)
            self.assertNotIn("start", state.device.commands)
            self.assertEqual(0, state.device.events_read)
            self.assertTrue(state.device.closed)
            self.assertTrue(state.server.closed)


if __name__ == "__main__":
    unittest.main()
