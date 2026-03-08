from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass
from difflib import SequenceMatcher
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable
from urllib.parse import urlparse


CaptionCallback = Callable[[str, float], None]


@dataclass(slots=True)
class ChromeTextBridgeConfig:
    host: str = "127.0.0.1"
    port: int = 8765
    path: str = "/caption"
    health_path: str = "/health"
    auth_token: str = ""
    min_chars: int = 8
    duplicate_ratio: float = 0.93
    max_payload_bytes: int = 32768


class _TextCleaner:
    _BANNED_OVERLAY_PATTERN = re.compile(
        r"(?i)\bsubtitulado\s+instant\S{0,1}neo\b"
    )

    def __init__(self, *, min_chars: int, duplicate_ratio: float) -> None:
        self._min_chars = max(min_chars, 1)
        self._duplicate_ratio = min(max(duplicate_ratio, 0.80), 0.9999)
        self._last_normalized = ""

    @staticmethod
    def _normalize(text: str) -> str:
        compact = text.lower().strip()
        compact = re.sub(r"\s+", " ", compact)
        compact = re.sub(r"[^\w\s]", "", compact)
        return compact

    def clean(self, raw_text: str) -> str | None:
        text = raw_text.strip()
        if not text:
            return None

        text = self._BANNED_OVERLAY_PATTERN.sub(" ", text)
        text = re.sub(r"\s+", " ", text).strip()
        if len(text) < self._min_chars:
            return None

        normalized = self._normalize(text)
        if len(normalized) < self._min_chars:
            return None
        if normalized == self._last_normalized:
            return None
        if self._last_normalized:
            ratio = SequenceMatcher(None, normalized, self._last_normalized).ratio()
            if ratio >= self._duplicate_ratio:
                return None

        self._last_normalized = normalized
        return text


class LiveChromeTextBridge:
    def __init__(self, config: ChromeTextBridgeConfig) -> None:
        self._config = config
        self._cleaner = _TextCleaner(
            min_chars=config.min_chars,
            duplicate_ratio=config.duplicate_ratio,
        )
        self._callback: CaptionCallback | None = None
        self._callback_lock = threading.Lock()

        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._error_lock = threading.Lock()
        self._last_error: Exception | None = None

    def start(self, callback: CaptionCallback) -> None:
        if self._thread and self._thread.is_alive():
            return

        self._stop_event.clear()
        with self._callback_lock:
            self._callback = callback

        owner = self

        class _BridgeHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:  # noqa: A003
                return

            def do_GET(self) -> None:  # noqa: N802
                owner._handle_get(self)

            def do_POST(self) -> None:  # noqa: N802
                owner._handle_post(self)

        self._server = ThreadingHTTPServer(
            (self._config.host, self._config.port),
            _BridgeHandler,
        )
        self._thread = threading.Thread(target=self._serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def pop_error(self) -> Exception | None:
        with self._error_lock:
            error = self._last_error
            self._last_error = None
            return error

    def _serve_forever(self) -> None:
        try:
            assert self._server is not None
            self._server.serve_forever(poll_interval=0.2)
        except Exception as exc:
            self._record_error(exc)
            self._stop_event.set()

    def _record_error(self, exc: Exception) -> None:
        with self._error_lock:
            self._last_error = exc

    def _handle_get(self, handler: BaseHTTPRequestHandler) -> None:
        path = urlparse(handler.path).path
        if path != self._config.health_path:
            self._send_json(handler, status=404, payload={"ok": False, "error": "not_found"})
            return
        self._send_json(handler, status=200, payload={"ok": True})

    def _handle_post(self, handler: BaseHTTPRequestHandler) -> None:
        path = urlparse(handler.path).path
        if path != self._config.path:
            self._send_json(handler, status=404, payload={"ok": False, "error": "not_found"})
            return

        expected_token = self._config.auth_token.strip()
        if expected_token:
            received_token = (handler.headers.get("X-Bridge-Token") or "").strip()
            if received_token != expected_token:
                self._send_json(handler, status=401, payload={"ok": False, "error": "unauthorized"})
                return

        try:
            content_length = int(handler.headers.get("Content-Length", "0") or "0")
        except ValueError:
            self._send_json(handler, status=400, payload={"ok": False, "error": "bad_content_length"})
            return
        if content_length <= 0 or content_length > self._config.max_payload_bytes:
            self._send_json(handler, status=413, payload={"ok": False, "error": "payload_too_large"})
            return

        try:
            raw = handler.rfile.read(content_length)
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            self._send_json(handler, status=400, payload={"ok": False, "error": "invalid_json"})
            return

        text = str(payload.get("text", "")).strip()
        cleaned = self._cleaner.clean(text)
        if cleaned:
            ts_value = payload.get("ts")
            ts = float(ts_value) if isinstance(ts_value, (int, float)) else time.time()
            callback = None
            with self._callback_lock:
                callback = self._callback
            if callback is not None:
                try:
                    callback(cleaned, ts)
                except Exception as exc:
                    self._record_error(exc)

        self._send_no_content(handler)

    @staticmethod
    def _send_no_content(handler: BaseHTTPRequestHandler) -> None:
        handler.send_response(204)
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()

    @staticmethod
    def _send_json(
        handler: BaseHTTPRequestHandler,
        *,
        status: int,
        payload: dict[str, object],
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

