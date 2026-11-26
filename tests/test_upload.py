"""Guided BOOT/RESET uploader tests; tools and USB are always simulated."""
from __future__ import annotations

from contextlib import ExitStack, redirect_stdout
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts import launcher


PORT = "COM-TEST-NOT-A-REAL-DEVICE"


def artifact_paths(root):
    packages = root / ".platformio" / "packages"
    build = root / ".pio" / "build" / "esp32cam"
    return {
        "tool": packages / "tool-esptoolpy" / "esptool.py",
        "0x1000": build / "bootloader.bin",
        "0x8000": build / "partitions.bin",
        "0xe000": packages / "framework-arduinoespressif32" / "tools" / "partitions" / "boot_app0.bin",
        "0x10000": build / "firmware.bin",
    }


def stage_artifacts(root, omit=None):
    for name, path in artifact_paths(root).items():
        if name != omit:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"test fixture; never flash this file")


class UploadTests(unittest.TestCase):
    def mocks(self, *, tty, results, input_mock=None):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(launcher.sys.stdin, "isatty", return_value=tty))
        command = stack.enter_context(patch.object(launcher.subprocess, "call", side_effect=results))
        prompt = stack.enter_context(patch("builtins.input", input_mock or Mock(return_value="")))
        stack.enter_context(patch.object(launcher.serial, "Serial", side_effect=AssertionError("Unexpected real USB access")))
        output = stack.enter_context(redirect_stdout(io.StringIO()))
        return command, prompt, output

    def test_guided_upload_compiles_then_waits_for_buttons_before_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "项目 空格"
            stage_artifacts(root)
            timeline = []

            def process(command, **kwargs):
                timeline.append("write" if "write_flash" in command else "build")
                return 0

            def acknowledge(message):
                timeline.append("input")
                return ""

            call, prompt, output = self.mocks(tty=True, results=process,
                                               input_mock=Mock(side_effect=acknowledge))
            self.assertEqual(launcher.build(root, PORT), PORT)
            self.assertEqual(timeline, ["build", "input", "write", "input"])
            build_command = call.call_args_list[0].args[0]
            self.assertEqual(build_command, [launcher.sys.executable, "-m", "platformio", "run", "-e", "esp32cam"])
            self.assertTrue(all("upload" not in invocation.args[0] for invocation in call.call_args_list))
            instructions = output.getvalue() + " ".join(str(item.args[0]) for item in prompt.call_args_list)
            self.assertIn("BOOT", instructions)
            self.assertIn("RESET", instructions)
            for obsolete_instruction in ("IO0接GND", "IO0-GND", "断开IO0", "GPIO0接GND"):
                self.assertNotIn(obsolete_instruction, instructions)
            self.assert_flash_command(call.call_args_list[1], root, PORT)

    def test_build_only_success_does_not_require_a_device_or_interaction(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            call, prompt, _ = self.mocks(tty=False, results=[0])
            self.assertIsNone(launcher.build(root))
            self.assertNotIn("upload", call.call_args.args[0])
            self.assertEqual(call.call_count, 1)
            prompt.assert_not_called()

    def test_noninteractive_upload_cannot_bypass_button_confirmation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stage_artifacts(root)
            call, prompt, _ = self.mocks(tty=False, results=[0])
            with self.assertRaises(RuntimeError):
                launcher.build(root, PORT)
            self.assertTrue(all("write_flash" not in invocation.args[0] for invocation in call.call_args_list))
            prompt.assert_not_called()

    def test_failed_build_only_never_enters_upload_recovery_even_with_tty(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stage_artifacts(root)
            call, prompt, _ = self.mocks(tty=True, results=[1])
            with self.assertRaises(RuntimeError):
                launcher.build(root)
            self.assertEqual(call.call_count, 1)
            prompt.assert_not_called()

    def test_compilation_failure_cannot_flash_stale_existing_artifacts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stage_artifacts(root)
            call, prompt, _ = self.mocks(tty=True, results=[1])
            with self.assertRaisesRegex(RuntimeError, "尚未烧录"):
                launcher.build(root, PORT)
            self.assertEqual(call.call_count, 1)
            self.assertNotIn("upload", call.call_args_list[0].args[0])
            self.assertTrue(all("write_flash" not in invocation.args[0] for invocation in call.call_args_list))
            prompt.assert_not_called()

    def assert_flash_command(self, invocation, root, port):
        command = invocation.args[0]
        paths = artifact_paths(root)
        self.assertEqual(command[:2], [launcher.sys.executable, str(paths["tool"])])
        for flag, value in (("--chip", "esp32"), ("--port", port), ("--baud", "115200"),
                            ("--before", "no_reset"), ("--after", "no_reset")):
            self.assertEqual(command[command.index(flag) + 1], value)
        self.assertIn("--no-stub", command)
        self.assertIn("write_flash", command)
        for offset in ("0x1000", "0x8000", "0xe000", "0x10000"):
            self.assertEqual(command[command.index(offset) + 1], str(paths[offset]))
        self.assertEqual(invocation.kwargs["cwd"], root)
        self.assertEqual(invocation.kwargs["env"]["PLATFORMIO_CORE_DIR"], str(root / ".platformio"))

    def test_failed_write_can_retry_after_buttons_and_detect_a_changed_port(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "项目 空格"
            stage_artifacts(root)
            timeline = []
            returns = iter([0, 1, 0])

            def process(command, **kwargs):
                timeline.append("write" if "write_flash" in command else "build")
                return next(returns)

            def acknowledge(prompt):
                timeline.append("input")
                return ""

            call, prompt, output = self.mocks(tty=True, results=process, input_mock=Mock(side_effect=acknowledge))
            with patch.object(launcher, "select_port", return_value="COM-RECONNECTED") as select:
                self.assertEqual(launcher.build(root, PORT), "COM-RECONNECTED")
            self.assertEqual(timeline, ["build", "input", "write", "input", "input", "write", "input"])
            select.assert_called_once_with(None)
            self.assertEqual(prompt.call_count, 4)
            self.assertIn("BOOT", output.getvalue())
            self.assert_flash_command(call.call_args_list[1], root, PORT)
            self.assert_flash_command(call.call_args_list[2], root, "COM-RECONNECTED")

    def test_missing_any_tool_or_image_refuses_flash_before_manual_prompt(self):
        for omitted in ("tool", "0x1000", "0x8000", "0xe000", "0x10000"):
            with self.subTest(omitted=omitted), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                stage_artifacts(root, omit=omitted)
                call, prompt, _ = self.mocks(tty=True, results=[0])
                with self.assertRaisesRegex(RuntimeError, "缺失"):
                    launcher.build(root, PORT)
                self.assertEqual(call.call_count, 1)
                prompt.assert_not_called()

    def test_cancelled_button_step_never_writes_even_if_artifacts_exist(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stage_artifacts(root)
            call, prompt, _ = self.mocks(tty=True, results=[0], input_mock=Mock(return_value="q"))
            with self.assertRaises(launcher.UserCancelled):
                launcher.build(root, PORT)
            self.assertEqual(call.call_count, 1)
            self.assertEqual(prompt.call_count, 1)

    def test_failed_write_can_be_cancelled_without_retrying_or_reselecting(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stage_artifacts(root)
            call, prompt, _ = self.mocks(tty=True, results=[0, 1],
                                          input_mock=Mock(side_effect=["", "n"]))
            with patch.object(launcher, "select_port") as select:
                with self.assertRaises(launcher.UserCancelled):
                    launcher.build(root, PORT)
            self.assertEqual(call.call_count, 2)
            select.assert_not_called()
            self.assertEqual(prompt.call_count, 2)


if __name__ == "__main__":
    unittest.main()
