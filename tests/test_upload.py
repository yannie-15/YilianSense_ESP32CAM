"""Automatic/ROM uploader control-flow tests; never run tools or open USB."""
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

    def test_automatic_upload_success_needs_no_interaction_or_fallback_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            call, prompt, _ = self.mocks(tty=False, results=[0])
            launcher.build(root, PORT)
            call.assert_called_once()
            command = call.call_args.args[0]
            self.assertEqual(command[:6], [launcher.sys.executable, "-m", "platformio", "run", "-e", "esp32cam"])
            self.assertEqual(command[6:], ["-t", "upload", "--upload-port", PORT])
            self.assertEqual(call.call_args.kwargs["cwd"], root)
            self.assertEqual(call.call_args.kwargs["env"]["PLATFORMIO_CORE_DIR"], str(root / ".platformio"))
            prompt.assert_not_called()

    def test_build_only_success_does_not_require_a_device_or_interaction(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            call, prompt, _ = self.mocks(tty=False, results=[0])
            launcher.build(root)
            self.assertNotIn("upload", call.call_args.args[0])
            self.assertEqual(call.call_count, 1)
            prompt.assert_not_called()

    def test_noninteractive_failed_upload_never_attempts_manual_flash(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stage_artifacts(root)
            call, prompt, _ = self.mocks(tty=False, results=[1])
            with self.assertRaisesRegex(RuntimeError, "烧录失败"):
                launcher.build(root, PORT)
            self.assertEqual(call.call_count, 1)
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
            call, prompt, _ = self.mocks(tty=True, results=[1, 1])
            with self.assertRaisesRegex(RuntimeError, "编译失败"):
                launcher.build(root, PORT)
            self.assertEqual(call.call_count, 2)
            self.assertIn("upload", call.call_args_list[0].args[0])
            self.assertNotIn("upload", call.call_args_list[1].args[0])
            self.assertTrue(all("write_flash" not in invocation.args[0] for invocation in call.call_args_list))
            prompt.assert_not_called()

    def test_manual_retry_requires_a_successful_fresh_build_and_correct_flash_map(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "项目 空格"
            stage_artifacts(root)
            timeline = []
            returns = iter([1, 0, 0])

            def process(command, **kwargs):
                timeline.append("rom" if "write_flash" in command else "upload" if "upload" in command else "build")
                return next(returns)

            def acknowledge(prompt):
                timeline.append("input")
                return ""

            call, prompt, output = self.mocks(tty=True, results=process, input_mock=Mock(side_effect=acknowledge))
            launcher.build(root, PORT)
            self.assertEqual(timeline[:4], ["upload", "build", "input", "rom"])
            self.assertGreaterEqual(prompt.call_count, 1)
            self.assertIn("BOOT", output.getvalue())
            command = call.call_args.args[0]
            paths = artifact_paths(root)
            self.assertEqual(command[:2], [launcher.sys.executable, str(paths["tool"])])
            for flag, value in (("--chip", "esp32"), ("--port", PORT), ("--baud", "115200"),
                                ("--before", "no_reset"), ("--after", "no_reset")):
                self.assertEqual(command[command.index(flag) + 1], value)
            self.assertIn("--no-stub", command)
            self.assertIn("write_flash", command)
            for offset in ("0x1000", "0x8000", "0xe000", "0x10000"):
                self.assertEqual(command[command.index(offset) + 1], str(paths[offset]))
            for invocation in call.call_args_list:
                self.assertEqual(invocation.kwargs["cwd"], root)
                self.assertEqual(invocation.kwargs["env"]["PLATFORMIO_CORE_DIR"], str(root / ".platformio"))

    def test_missing_any_tool_or_image_refuses_flash_before_manual_prompt(self):
        for omitted in ("tool", "0x1000", "0x8000", "0xe000", "0x10000"):
            with self.subTest(omitted=omitted), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                stage_artifacts(root, omit=omitted)
                call, prompt, _ = self.mocks(tty=True, results=[1, 0])
                with self.assertRaisesRegex(RuntimeError, "缺失"):
                    launcher.build(root, PORT)
                self.assertEqual(call.call_count, 2)
                prompt.assert_not_called()

    def test_failed_rom_retry_reports_failure_and_never_claims_success(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stage_artifacts(root)
            call, prompt, _ = self.mocks(tty=True, results=[1, 0, 1])
            with self.assertRaisesRegex(RuntimeError, "ROM烧录失败"):
                launcher.build(root, PORT)
            self.assertEqual(call.call_count, 3)
            self.assertEqual(prompt.call_count, 1)


if __name__ == "__main__":
    unittest.main()
