"""Authenticated local JPEG receiver with collision-free daily storage.

The token lives only in memory. HTTP access logs and request bodies are never
written to disk. This service is intended for the phone hotspot LAN.
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import re
import secrets
import socket
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable
import uuid
import warnings

from PIL import Image, UnidentifiedImageError


_CAPTURE_NAME = re.compile(r"capture_([0-9]{2}-[0-9]{2})_([0-9]+)\.jpg\Z")
_SEQUENCE = re.compile(r"[1-9][0-9]*\Z")
MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_IMAGE_PIXELS = 16 * 1024 * 1024


class InvalidCapture(ValueError):
    """An uploaded body is not a complete, supported JPEG."""


def validate_jpeg(payload: bytes) -> None:
    """Decode the full image; signatures alone do not detect corrupt uploads."""
    if not payload.startswith(b"\xff\xd8") or not payload.endswith(b"\xff\xd9"):
        raise InvalidCapture("Incomplete JPEG")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(payload)) as picture:
                if picture.format != "JPEG":
                    raise InvalidCapture("JPEG required")
                if picture.width * picture.height > MAX_IMAGE_PIXELS:
                    raise InvalidCapture("Image dimensions exceed limit")
                picture.verify()
            with Image.open(io.BytesIO(payload)) as picture:
                picture.load()
    except (OSError, ValueError, SyntaxError, UnidentifiedImageError,
            Image.DecompressionBombWarning, Image.DecompressionBombError) as error:
        raise InvalidCapture("Invalid JPEG") from error


def _save_daily(output_dir: Path, payload: bytes, received_at: datetime) -> Path:
    """Publish a complete file atomically without replacing any existing file.

    A hard link is the portable no-replace atomic publication operation on the
    local NTFS/APFS/ext4 filesystems. An unsupported filesystem produces a clear
    storage error instead of silently weakening the no-overwrite guarantee.
    Names use the local receive minute and a counter that resumes across
    sessions for that minute. Legacy daily-only names remain untouched.
    """
    day = output_dir / received_at.strftime("%Y-%m-%d")
    day.mkdir(parents=True, exist_ok=True)
    if day.is_symlink() or day.resolve().parent != output_dir:
        raise OSError("Capture date directory must stay inside output directory")
    minute = received_at.strftime("%H-%M")
    largest = 0
    for item in day.iterdir():
        match = _CAPTURE_NAME.fullmatch(item.name)
        if match and match.group(1) == minute:
            largest = max(largest, int(match.group(2)))
    temporary = day / (".capture_" + uuid.uuid4().hex + ".part")
    try:
        with temporary.open("xb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        while True:
            largest += 1
            destination = day / f"capture_{minute}_{largest:02d}.jpg"
            try:
                os.link(temporary, destination)
                return destination
            except FileExistsError:
                # A simultaneous receiver or a prior run owns this name.
                continue
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            # Publication has already succeeded if there is a destination. A
            # temporary-file cleanup failure must not cause a duplicate retry.
            pass


class _HTTPServer(ThreadingHTTPServer):
    daemon_threads = False
    block_on_close = True
    allow_reuse_address = False

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(10)
        return connection, address

    def handle_error(self, request, client_address):
        # Default HTTPServer tracebacks can include application/request data.
        # The caller receives a storage/status error through the HTTP response.
        pass


class CaptureServer:
    """A one-session receiver, usable as a context manager.

    ``on_capture(path, count)`` runs after durable publication. ``ready_event``
    means that the authenticated device reached /hello. ``complete_event`` means
    all distinct sequences have been saved, not merely that a timer expired.
    """

    def __init__(
        self,
        output_dir: str | Path,
        token: str | None = None,
        expected_count: int = 15,
        host: str = "127.0.0.1",
        port: int = 0,
        on_capture: Callable[[Path, int], None] | None = None,
        clock: Callable[[], datetime] | None = None,
        max_image_bytes: int = MAX_IMAGE_BYTES,
    ):
        if isinstance(expected_count, bool) or not isinstance(expected_count, int) or expected_count < 1:
            raise ValueError("expected_count must be a positive integer")
        if max_image_bytes < 1:
            raise ValueError("max_image_bytes must be positive")
        self.output_dir = Path(output_dir).resolve()
        self.token = token or secrets.token_urlsafe(32)
        if (not self.token.isascii() or len(self.token) < 16 or len(self.token) > 256
                or any(character.isspace() or ord(character) < 33 for character in self.token)):
            raise ValueError("Session token must be 16-256 visible ASCII characters")
        self.expected_count = expected_count
        self.host = host
        self.port = port
        self.on_capture = on_capture
        self.clock = clock or datetime.now
        self.max_image_bytes = max_image_bytes
        self.ready_event = threading.Event()
        self.complete_event = threading.Event()
        self.hello_info: dict = {}
        self.last_error: str | None = None
        self._captures: dict[int, tuple[str, Path]] = {}
        self._lock = threading.Lock()
        self._server: _HTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def received_count(self) -> int:
        with self._lock:
            return len(self._captures)

    def start(self) -> CaptureServer:
        if self._server is not None:
            raise RuntimeError("Receiver is already running")
        self.output_dir.mkdir(parents=True, exist_ok=True)
        owner = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "YilianSense/0.1.0"
            sys_version = ""

            def log_message(self, format, *args):
                pass

            def _reply(self, status: int, body: dict):
                content = json.dumps(body, ensure_ascii=True).encode("ascii")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                try:
                    self.wfile.write(content)
                except (OSError, socket.timeout):
                    # A lost ACK is safe: a retry of this sequence is idempotent.
                    pass

            def do_GET(self):
                self._reply(405, {"ok": False, "error": "POST required"})

            def _drain_rejected_body(self):
                # Consume a bounded, normally framed request before closing.
                # Closing with unread bytes can turn a 401 into TCP RST on
                # Windows when the client sends headers and body separately.
                lengths = self.headers.get_all("Content-Length", [])
                if (self.headers.get("Transfer-Encoding") is not None or len(lengths) != 1
                        or len(lengths[0]) > 8 or not lengths[0].isascii()
                        or not lengths[0].isdigit()):
                    return
                remaining = int(lengths[0])
                if remaining > owner.max_image_bytes:
                    return
                try:
                    while remaining:
                        block = self.rfile.read(min(remaining, 65536))
                        if not block:
                            break
                        remaining -= len(block)
                except (OSError, socket.timeout):
                    pass

            def do_POST(self):
                tokens = self.headers.get_all("X-Session-Token", [])
                if len(tokens) != 1 or not hmac.compare_digest(
                    tokens[0].encode("utf-8"), owner.token.encode("ascii")
                ):
                    self._drain_rejected_body()
                    self._reply(401, {"ok": False, "error": "Invalid session"})
                    return
                if self.path not in ("/hello", "/capture"):
                    self._reply(404, {"ok": False, "error": "Unknown endpoint"})
                    return
                lengths = self.headers.get_all("Content-Length", [])
                if (self.headers.get("Transfer-Encoding") is not None or len(lengths) != 1
                        or len(lengths[0]) > 10 or not lengths[0].isascii()
                        or not lengths[0].isdigit()):
                    self._reply(400, {"ok": False, "error": "Content-Length required"})
                    return
                length = int(lengths[0])
                limit = 4096 if self.path == "/hello" else owner.max_image_bytes
                if length < 1 or length > limit:
                    self._reply(413, {"ok": False, "error": "Body size exceeds limit"})
                    return
                try:
                    payload = self.rfile.read(length)
                except (OSError, socket.timeout):
                    self._reply(408, {"ok": False, "error": "Upload timed out"})
                    return
                if len(payload) != length:
                    self._reply(400, {"ok": False, "error": "Incomplete upload"})
                    return
                received_at = owner.clock()
                if self.path == "/hello":
                    self._hello(payload)
                else:
                    self._capture(payload, received_at)

            def _hello(self, payload: bytes):
                try:
                    information = json.loads(payload)
                except (ValueError, UnicodeError):
                    self._reply(400, {"ok": False, "error": "JSON object required"})
                    return
                if not isinstance(information, dict):
                    self._reply(400, {"ok": False, "error": "JSON object required"})
                    return
                if ("planned" in information and
                        (type(information["planned"]) is not int or
                         information["planned"] != owner.expected_count)):
                    self._reply(409, {"ok": False, "error": "Capture plan mismatch"})
                    return
                # Retain only bounded, non-secret metadata, never an arbitrary body.
                # Each /hello opens a new session: a board that rebooted (for
                # example after being switched from USB to an external supply)
                # restarts its sequence at 1, so the previous map is cleared to
                # keep retry-idempotency without rejecting the new run.
                with owner._lock:
                    owner._captures.clear()
                    owner.complete_event.clear()
                    owner.hello_info = {
                        key: str(information.get(key, ""))[:128]
                        for key in ("device_id", "firmware")
                    }
                    owner.ready_event.set()
                self._reply(200, {"ok": True, "expected_count": owner.expected_count})

            def _capture(self, payload: bytes, received_at: datetime):
                if not owner.ready_event.is_set():
                    self._reply(409, {"ok": False, "error": "Device hello required"})
                    return
                sequences = self.headers.get_all("X-Capture-Sequence", [])
                if (len(sequences) != 1 or _SEQUENCE.fullmatch(sequences[0]) is None
                        or len(sequences[0]) > 10):
                    self._reply(400, {"ok": False, "error": "Invalid capture sequence"})
                    return
                sequence = int(sequences[0])
                if sequence > owner.expected_count:
                    self._reply(400, {"ok": False, "error": "Capture sequence exceeds plan"})
                    return
                if self.headers.get_content_type() != "image/jpeg":
                    self._reply(415, {"ok": False, "error": "image/jpeg required"})
                    return
                digest = hashlib.sha256(payload).hexdigest()
                try:
                    validate_jpeg(payload)
                except InvalidCapture:
                    self._reply(400, {"ok": False, "error": "Invalid JPEG"})
                    return
                with owner._lock:
                    previous = owner._captures.get(sequence)
                    if previous is not None:
                        if previous[0] != digest:
                            self._reply(409, {"ok": False, "error": "Sequence content mismatch"})
                            return
                        self._reply(200, {"ok": True, "sequence": sequence,
                                          "received": len(owner._captures)})
                        return
                    try:
                        path = _save_daily(owner.output_dir, payload, received_at)
                    except OSError:
                        owner.last_error = (
                            "Cannot save capture: check free space, permissions and "
                            "local filesystem hard-link support (NTFS/APFS/ext4)."
                        )
                        self._reply(500, {"ok": False, "error": "Capture storage failed"})
                        return
                    owner._captures[sequence] = (digest, path)
                    owner.last_error = None
                    count = len(owner._captures)
                    if count == owner.expected_count:
                        owner.complete_event.set()
                self._reply(201, {"ok": True, "sequence": sequence, "received": count})
                if owner.on_capture is not None:
                    try:
                        owner.on_capture(path, count)
                    except Exception:
                        # A UI/log callback cannot turn a persisted image into failure.
                        owner.last_error = "Capture saved, but progress callback failed."

        self._server = _HTTPServer((self.host, self.port), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.1},
            name="yiliansense-receiver",
            daemon=True,
        )
        self._thread.start()
        return self

    def stop(self):
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            if self._thread is not None:
                self._thread.join(timeout=15)
            self._server = None
            self._thread = None

    def __enter__(self) -> CaptureServer:
        return self.start()

    def __exit__(self, exc_type, exc_value, traceback):
        self.stop()
