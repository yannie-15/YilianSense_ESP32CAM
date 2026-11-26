"""Real loopback HTTP/storage tests; no ESP32 or network access required."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr
from datetime import datetime
import http.client
import io
import json
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch

from PIL import Image

from server.receiver import CaptureServer
from server import receiver as receiver_module


def jpeg(color="red"):
    stream = io.BytesIO()
    Image.new("RGB", (32, 24), color).save(stream, format="JPEG")
    return stream.getvalue()


class ReceiverTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.now = datetime(2026, 11, 26, 10, 0, 0)
        self.progress = []
        self.receiver = CaptureServer(
            self.root, expected_count=3, clock=lambda: self.now,
            on_capture=lambda path, count: self.progress.append((path, count)),
        ).start()
        self.addCleanup(self.temporary.cleanup)
        self.addCleanup(self.receiver.stop)
        self.picture = jpeg()

    def request(self, path, payload, headers=None, server=None):
        server = server or self.receiver
        connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
        self.addCleanup(connection.close)
        defaults = {"X-Session-Token": server.token}
        if path == "/capture":
            defaults.update({"Content-Type": "image/jpeg", "X-Capture-Sequence": "1"})
        else:
            defaults["Content-Type"] = "application/json"
        defaults.update(headers or {})
        connection.request("POST", path, body=payload, headers=defaults)
        response = connection.getresponse()
        return response.status, json.loads(response.read())

    def hello(self, server=None):
        server = server or self.receiver
        return self.request("/hello", json.dumps({
            "device_id": "esp32-test", "firmware": "0.1.0", "planned": server.expected_count,
        }).encode(), server=server)

    def test_authenticated_hello_sets_ready_and_preserves_safe_metadata_only(self):
        status, response = self.request("/hello", json.dumps({
            "planned": 3, "device_id": "esp32-test", "password": "do-not-store",
        }).encode())
        self.assertEqual(200, status)
        self.assertTrue(response["ok"])
        self.assertTrue(self.receiver.ready_event.is_set())
        self.assertEqual({"device_id": "esp32-test", "firmware": ""}, self.receiver.hello_info)
        self.assertEqual([], list(self.root.iterdir()))

    def test_missing_or_wrong_token_never_readies_or_saves(self):
        for token in ("", "wrong-token-1234567890"):
            with self.subTest(token=token):
                status, response = self.request("/hello", b"{}", {"X-Session-Token": token})
                self.assertEqual(401, status)
                self.assertNotIn(self.receiver.token, json.dumps(response))
        self.assertFalse(self.receiver.ready_event.is_set())
        self.assertEqual([], list(self.root.iterdir()))

    def test_capture_requires_hello(self):
        status, _ = self.request("/capture", self.picture)
        self.assertEqual(409, status)
        self.assertEqual(0, self.receiver.received_count)

    def test_hello_rejects_bad_json_and_mismatched_plan(self):
        for payload, expected in ((b"broken", 400), (b"[]", 400),
                                  (b'{"planned": 15}', 409), (b'{"planned": true}', 409)):
            with self.subTest(payload=payload):
                self.assertEqual(expected, self.request("/hello", payload)[0])
        self.assertFalse(self.receiver.ready_event.is_set())

    def test_daily_names_follow_receive_date_across_midnight(self):
        self.now = datetime(2026, 11, 26, 23, 59, 59)
        self.hello()
        self.assertEqual(201, self.request("/capture", self.picture)[0])
        first = self.root / "2026-11-26" / "capture_23-59_01.jpg"
        self.assertEqual(self.picture, first.read_bytes())
        self.now = datetime(2026, 11, 27, 0, 0, 1)
        self.assertEqual(201, self.request("/capture", self.picture,
                                         {"X-Capture-Sequence": "2"})[0])
        second = self.root / "2026-11-27" / "capture_00-00_01.jpg"
        self.assertEqual(self.picture, second.read_bytes())
        self.assertTrue(first.name.isascii())
        self.assertTrue(second.parent.name.isascii())

    def test_existing_files_and_repeated_runs_are_never_overwritten(self):
        day = self.root / "2026-11-26"
        day.mkdir()
        existing = day / "capture_10-00_04.jpg"
        existing.write_bytes(b"existing experiment data")
        self.hello()
        self.assertEqual(201, self.request("/capture", self.picture)[0])
        self.assertEqual(b"existing experiment data", existing.read_bytes())
        self.assertEqual(self.picture, (day / "capture_10-00_05.jpg").read_bytes())
        with CaptureServer(self.root, clock=lambda: self.now, expected_count=1) as another:
            self.hello(another)
            self.assertEqual(201, self.request("/capture", self.picture, server=another)[0])
        self.assertEqual(self.picture, (day / "capture_10-00_06.jpg").read_bytes())

    def test_ten_second_captures_use_six_numbers_inside_one_minute(self):
        with CaptureServer(self.root, clock=lambda: self.now, expected_count=6) as another:
            self.hello(another)
            for sequence, second in enumerate(range(0, 60, 10), 1):
                self.now = datetime(2026, 11, 26, 10, 0, second)
                self.assertEqual(201, self.request(
                    "/capture", self.picture, {"X-Capture-Sequence": str(sequence)},
                    server=another,
                )[0])
            self.assertEqual(6, another.received_count)
            self.assertTrue(another.complete_event.wait(1))
        files = sorted((self.root / "2026-11-26").glob("*.jpg"))
        self.assertEqual([f"capture_10-00_{number:02d}.jpg" for number in range(1, 7)],
                         [picture.name for picture in files])
        self.assertTrue(all(picture.read_bytes() == self.picture for picture in files))

    def test_minute_and_hour_changes_start_a_new_minute_number(self):
        self.hello()
        for sequence, received_at in enumerate((datetime(2026, 11, 26, 10, 59, 59),
                                               datetime(2026, 11, 26, 11, 0, 0),
                                               datetime(2026, 11, 26, 11, 1, 0)), 1):
            self.now = received_at
            self.assertEqual(201, self.request(
                "/capture", self.picture, {"X-Capture-Sequence": str(sequence)},
            )[0])
        self.assertEqual(["capture_10-59_01.jpg", "capture_11-00_01.jpg", "capture_11-01_01.jpg"],
                         sorted(picture.name for picture in self.root.rglob("*.jpg")))

    def test_clock_returning_to_an_existing_minute_continues_its_number(self):
        self.hello()
        for sequence, minute in enumerate((0, 1, 0), 1):
            self.now = datetime(2026, 11, 26, 10, minute, 10)
            self.assertEqual(201, self.request(
                "/capture", self.picture, {"X-Capture-Sequence": str(sequence)},
            )[0])
        self.assertEqual(["capture_10-00_01.jpg", "capture_10-00_02.jpg", "capture_10-01_01.jpg"],
                         sorted(picture.name for picture in self.root.rglob("*.jpg")))

    def test_legacy_daily_names_are_preserved_and_do_not_set_minute_number(self):
        day = self.root / "2026-11-26"
        day.mkdir()
        legacy = {day / "capture_0001.jpg": b"first historical experiment",
                  day / "capture_9999.jpg": b"last historical experiment"}
        for picture, content in legacy.items():
            picture.write_bytes(content)
        self.hello()
        for sequence in (1, 2):
            self.assertEqual(201, self.request(
                "/capture", self.picture, {"X-Capture-Sequence": str(sequence)},
            )[0])
        for picture, content in legacy.items():
            self.assertEqual(content, picture.read_bytes())
        self.assertEqual(self.picture, (day / "capture_10-00_01.jpg").read_bytes())
        self.assertEqual(self.picture, (day / "capture_10-00_02.jpg").read_bytes())
        self.assertEqual(4, len(list(day.glob("*.jpg"))))

    def test_minute_numbers_beyond_two_digits_follow_numeric_maximum(self):
        day = self.root / "2026-11-26"
        day.mkdir()
        existing = {day / "capture_10-00_99.jpg": b"existing 99",
                    day / "capture_10-00_101.jpg": b"existing 101",
                    day / "capture_09-59_999.jpg": b"another minute"}
        for picture, content in existing.items():
            picture.write_bytes(content)
        self.hello()
        for sequence in (1, 2):
            self.assertEqual(201, self.request(
                "/capture", self.picture, {"X-Capture-Sequence": str(sequence)},
            )[0])
        self.assertEqual(self.picture, (day / "capture_10-00_102.jpg").read_bytes())
        self.assertEqual(self.picture, (day / "capture_10-00_103.jpg").read_bytes())
        self.assertFalse((day / "capture_10-00_100.jpg").exists())
        for picture, content in existing.items():
            self.assertEqual(content, picture.read_bytes())

    def test_lost_ack_retry_is_idempotent_even_after_midnight(self):
        self.hello()
        self.assertEqual(201, self.request("/capture", self.picture)[0])
        self.now = datetime(2026, 11, 27, 0, 0, 1)
        status, result = self.request("/capture", self.picture)
        self.assertEqual(200, status)
        self.assertEqual(1, result["received"])
        self.assertEqual(1, self.receiver.received_count)
        self.assertEqual(1, len(list(self.root.rglob("*.jpg"))))
        self.assertFalse((self.root / "2026-11-27").exists())

    def test_sequence_cannot_be_reused_for_different_content(self):
        self.hello()
        self.request("/capture", self.picture)
        self.assertEqual(409, self.request("/capture", jpeg("blue"))[0])
        self.assertEqual(self.picture, next(self.root.rglob("*.jpg")).read_bytes())

    def test_completion_requires_every_distinct_sequence(self):
        self.hello()
        for sequence in (3, 1, 1):
            self.request("/capture", self.picture, {"X-Capture-Sequence": str(sequence)})
        self.assertEqual(2, self.receiver.received_count)
        self.assertFalse(self.receiver.complete_event.is_set())
        self.request("/capture", self.picture, {"X-Capture-Sequence": "2"})
        self.assertTrue(self.receiver.complete_event.wait(1))
        self.assertEqual(3, self.receiver.received_count)

    def test_invalid_sequences_are_rejected(self):
        self.hello()
        for sequence in ("0", "-1", "4", "01", "1.5", "999999999999999"):
            with self.subTest(sequence=sequence):
                self.assertEqual(400, self.request("/capture", self.picture,
                                                 {"X-Capture-Sequence": sequence})[0])
        self.assertEqual([], list(self.root.iterdir()))

    def test_truncated_and_corrupt_jpeg_are_not_saved(self):
        self.hello()
        for payload in (b"not an image", self.picture[:-2], b"\xff\xd8broken\xff\xd9"):
            with self.subTest(payload=payload[:10]):
                self.assertEqual(400, self.request("/capture", payload)[0])
        self.assertEqual(0, self.receiver.received_count)
        self.assertEqual([], list(self.root.iterdir()))

    def test_content_type_and_size_are_checked(self):
        self.hello()
        self.assertEqual(415, self.request("/capture", self.picture,
                                         {"Content-Type": "application/octet-stream"})[0])
        self.receiver.max_image_bytes = len(self.picture) - 1
        self.assertEqual(413, self.request("/capture", self.picture)[0])
        self.assertEqual([], list(self.root.iterdir()))

    def test_short_request_body_does_not_create_partial_file(self):
        self.hello()
        with socket.create_connection(("127.0.0.1", self.receiver.port), timeout=3) as connection:
            header = (
                "POST /capture HTTP/1.1\r\nHost: localhost\r\n"
                f"X-Session-Token: {self.receiver.token}\r\n"
                "X-Capture-Sequence: 1\r\nContent-Type: image/jpeg\r\n"
                "Content-Length: 1000\r\n\r\n"
            )
            connection.sendall(header.encode() + b"short")
            connection.shutdown(socket.SHUT_WR)
            self.assertIn(b" 400 ", connection.recv(4096))
        self.assertEqual([], list(self.root.iterdir()))

    def test_disk_failure_does_not_ack_or_advance_count(self):
        self.hello()
        with patch("server.receiver.os.link", side_effect=OSError("disk full")):
            self.assertEqual(500, self.request("/capture", self.picture)[0])
        self.assertEqual(0, self.receiver.received_count)
        self.assertFalse(self.receiver.complete_event.is_set())
        self.assertIsNotNone(self.receiver.last_error)
        self.assertEqual([], list(self.root.rglob("*.jpg")))
        self.assertEqual([], list(self.root.rglob("*.part")))
        self.assertEqual(201, self.request("/capture", self.picture)[0])

    def test_parallel_sessions_cannot_overwrite_the_same_minute_number(self):
        self.hello()
        with CaptureServer(self.root, clock=lambda: self.now, expected_count=1) as another:
            self.hello(another)
            with ThreadPoolExecutor(max_workers=2) as workers:
                replies = list(workers.map(
                    lambda receiver: self.request("/capture", self.picture, server=receiver)[0],
                    (self.receiver, another),
                ))
        self.assertEqual([201, 201], replies)
        files = sorted(self.root.rglob("*.jpg"))
        self.assertEqual(["capture_10-00_01.jpg", "capture_10-00_02.jpg"],
                         [item.name for item in files])
        self.assertTrue(all(item.read_bytes() == self.picture for item in files))

    def test_no_request_or_token_is_written_to_stderr(self):
        log = io.StringIO()
        with redirect_stderr(log):
            self.request("/hello", b"not-json", {"X-Session-Token": "secret-credentials-12345"})
            self.hello()
            self.request("/capture", self.picture)
        self.assertEqual("", log.getvalue())

    def test_failed_progress_callback_does_not_change_success(self):
        def fail(path, count):
            raise RuntimeError("callback failure")

        self.receiver.on_capture = fail
        self.hello()
        self.assertEqual(201, self.request("/capture", self.picture)[0])
        self.assertEqual(1, self.receiver.received_count)
        self.assertEqual(200, self.request("/capture", self.picture)[0])

    def test_stop_waits_for_an_active_upload_to_finish_publication_and_callback(self):
        self.hello()
        saving = threading.Event()
        allow_save = threading.Event()
        closing = threading.Event()
        stopped = threading.Event()
        save_daily = receiver_module._save_daily
        http_server = self.receiver._server
        close_http_server = http_server.server_close

        def delayed_save(*arguments):
            saving.set()
            if not allow_save.wait(3):
                raise OSError("Test did not release upload")
            return save_daily(*arguments)

        def observed_close():
            # At this point serve_forever has already shut down. The remaining
            # work is joining request threads; no socket timeout is needed.
            closing.set()
            return close_http_server()

        def stop():
            self.receiver.stop()
            stopped.set()

        with ThreadPoolExecutor(max_workers=2) as workers:
            with patch("server.receiver._save_daily", side_effect=delayed_save), \
                    patch.object(http_server, "server_close", side_effect=observed_close):
                upload = workers.submit(self.request, "/capture", self.picture)
                try:
                    self.assertTrue(saving.wait(2), "Upload did not reach publication")
                    shutdown = workers.submit(stop)
                    self.assertTrue(closing.wait(2), "Shutdown did not reach worker join")
                    self.assertFalse(stopped.wait(0.1), "stop returned while upload was still active")
                    self.assertEqual([], list(self.root.rglob("*.jpg")))
                finally:
                    allow_save.set()
                self.assertEqual(201, upload.result(timeout=3)[0])
                shutdown.result(timeout=3)

        self.assertTrue(stopped.is_set())
        self.assertEqual(1, self.receiver.received_count)
        files = list(self.root.rglob("*.jpg"))
        self.assertEqual(1, len(files))
        self.assertEqual(self.picture, files[0].read_bytes())
        self.assertEqual([(files[0], 1)], self.progress)
        self.assertEqual([], list(self.root.rglob("*.part")))
        self.assertIsNone(self.receiver._server)


if __name__ == "__main__":
    unittest.main()
