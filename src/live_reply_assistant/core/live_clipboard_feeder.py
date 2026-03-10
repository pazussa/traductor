from __future__ import annotations

import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Callable


ClipboardSummaryFn = Callable[[str], str]


class _XInputListener:
    def __init__(
        self,
        *,
        trigger_fn: Callable[[], None],
        error_fn: Callable[[Exception], None],
        trigger_keycodes: set[int],
        modifier_keycodes: set[int],
        device_id: int,
    ) -> None:
        self._trigger_fn = trigger_fn
        self._error_fn = error_fn
        self._trigger_keycodes = set(trigger_keycodes)
        self._modifier_keycodes = set(modifier_keycodes)
        self._device_id = int(device_id)
        self._proc: subprocess.Popen[str] | None = None
        self._thread: threading.Thread | None = None
        self._running = threading.Event()
        self._pressed_modifiers: set[int] = set()

    def start(self) -> None:
        executable = shutil.which("xinput")
        if not executable:
            raise RuntimeError("No se encontro `xinput` para escuchar la tecla dedicada.")

        self._proc = subprocess.Popen(
            [executable, "test-xi2", str(self._device_id)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        self._running.set()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running.clear()
        proc = self._proc
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
            self._proc = None

    def _run(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            self._error_fn(RuntimeError("No se pudo iniciar la lectura de eventos XInput."))
            return

        current_event = ""
        try:
            for raw_line in proc.stdout:
                if not self._running.is_set():
                    break
                line = raw_line.strip()
                if not line:
                    continue
                if line.startswith("EVENT type"):
                    current_event = line
                    continue
                if not line.startswith("detail:"):
                    continue
                try:
                    detail = int(line.split(":", 1)[1].strip())
                except ValueError:
                    continue
                if "RawKeyPress" in current_event:
                    if detail in self._modifier_keycodes:
                        self._pressed_modifiers.add(detail)
                    elif detail in self._trigger_keycodes and self._pressed_modifiers:
                        self._trigger_fn()
                    continue
                if "RawKeyRelease" in current_event:
                    if detail in self._modifier_keycodes:
                        self._pressed_modifiers.discard(detail)
        except Exception as exc:
            self._error_fn(exc)
        finally:
            if self._running.is_set() and proc.poll() not in (0, -15, -9, None):
                self._error_fn(
                    RuntimeError(
                        f"El listener XInput termino inesperadamente con codigo {proc.poll()}."
                    )
                )


@dataclass(slots=True)
class LiveClipboardFeederConfig:
    initial_delay_sec: float = 5.0
    min_overlap_chars: int = 8
    max_context_chars: int = 6000
    dedupe_window: int = 40
    min_summary_chars: int = 24
    summary_cooldown_sec: float = 0.6
    clipboard_clear_delay_sec: float = 0.18
    trigger_cooldown_sec: float = 0.12


class LiveClipboardFeeder:
    _WS_PATTERN = re.compile(r"\s+")
    _NON_ALNUM_PATTERN = re.compile(r"[^\w\s]")
    _PASTE_HOTKEY_LABEL = "Ctrl+V"

    def __init__(
        self,
        config: LiveClipboardFeederConfig,
        summary_fn: ClipboardSummaryFn,
    ) -> None:
        self._config = config
        self._summary_fn = summary_fn
        self._segment_context = ""
        self._last_visible_text = ""
        self._consumed_visible_text = ""
        self._version = 0
        self._recent_norm: deque[str] = deque(maxlen=max(config.dedupe_window, 6))
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._summary_thread: threading.Thread | None = None
        self._listener = None
        self._error_lock = threading.Lock()
        self._last_error: Exception | None = None
        self._clipboard_ops: queue.Queue[tuple[str, str]] = queue.Queue()
        self._clipboard_pending = False
        self._last_summarized_version = 0
        self._last_summary_ts = 0.0
        self._active_payload = ""
        self._clear_payload = ""
        self._clear_requested_at = 0.0
        self._keyboard_module = None
        self._paste_requested = False
        self._last_paste_request_ts = 0.0
        self._root = None
        self._x11_output_display = None
        self._trigger_vks: set[int] = set()
        self._modifier_vks: set[int] = set()

    def start(self) -> None:
        if self._summary_thread and self._summary_thread.is_alive():
            return

        self._root = self._create_clipboard_root()
        self._stop_event.clear()
        self._summary_thread = threading.Thread(target=self._run_summary_loop, daemon=True)
        self._summary_thread.start()
        self._listener = self._create_hotkey_listener()
        self._listener.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._listener is not None:
            self._listener.stop()
            self._listener = None
        if self._summary_thread and self._summary_thread.is_alive():
            self._summary_thread.join(timeout=2.0)
        if self._root is not None:
            try:
                self._clear_clipboard()
                self._root.destroy()
            except Exception:
                pass
            self._root = None
        if self._x11_output_display is not None:
            try:
                self._x11_output_display.close()
            except Exception:
                pass
            self._x11_output_display = None

    def enqueue(self, text: str) -> None:
        merged = self._merge_caption(text)
        if not merged:
            return
        with self._lock:
            self._segment_context += merged
            if len(self._segment_context) > self._config.max_context_chars:
                self._segment_context = self._segment_context[
                    -self._config.max_context_chars :
                ]
            self._version += 1

    def pop_error(self) -> Exception | None:
        with self._error_lock:
            error = self._last_error
            self._last_error = None
            return error

    def pump(self) -> None:
        root = self._root
        if root is not None:
            root.update_idletasks()
            root.update()

        while True:
            try:
                operation, payload = self._clipboard_ops.get_nowait()
            except queue.Empty:
                break

            if operation == "set":
                self._set_clipboard(payload)
                self._active_payload = payload

        should_paste = False
        with self._lock:
            if self._paste_requested:
                self._paste_requested = False
                should_paste = True
        if should_paste:
            self._trigger_paste_action()

        if self._clear_requested_at and time.time() >= self._clear_requested_at:
            payload = self._clear_payload
            current = self._get_clipboard_text()
            if payload and current == payload:
                self._clear_clipboard()
                if self._active_payload == payload:
                    self._active_payload = ""
            self._clear_requested_at = 0.0
            self._clear_payload = ""

    def _mark_payload_consumed(self) -> None:
        with self._lock:
            if not self._clipboard_pending:
                return
            self._clipboard_pending = False
            self._segment_context = ""
            self._recent_norm.clear()
            self._consumed_visible_text = self._last_visible_text
            self._last_summarized_version = self._version

    def _schedule_clipboard_clear(self) -> None:
        payload = self._active_payload
        if not payload:
            return
        self._clear_payload = payload
        self._clear_requested_at = time.time() + max(
            self._config.clipboard_clear_delay_sec,
            0.0,
        )

    def _trigger_paste_action(self) -> None:
        with self._lock:
            pending = self._clipboard_pending
            payload = self._active_payload

        if not payload:
            payload = self._build_payload_on_demand()
            if payload:
                self._set_clipboard(payload)
                with self._lock:
                    self._active_payload = payload
                    self._clipboard_pending = True
                return
        if not pending or not payload:
            return

        if self._get_clipboard_text() != payload:
            self._set_clipboard(payload)
            return

        self._mark_payload_consumed()
        self._schedule_clipboard_clear()

    def _build_payload_on_demand(self) -> str:
        with self._lock:
            context = self._segment_context.strip()
            visible = self._last_visible_text.strip()

        min_trigger_chars = min(self._config.min_summary_chars, 6)
        source = context if len(context) >= min_trigger_chars else visible
        if len(source) < min_trigger_chars:
            return ""

        summary = " ".join(self._summary_fn(source).split())
        return summary.strip()

    def _run_summary_loop(self) -> None:
        try:
            if self._config.initial_delay_sec > 0:
                self._stop_event.wait(self._config.initial_delay_sec)

            while not self._stop_event.is_set():
                with self._lock:
                    version = self._version
                    context = self._segment_context.strip()

                now = time.time()
                if (
                    not context
                    or version <= self._last_summarized_version
                    or len(context) < self._config.min_summary_chars
                    or (now - self._last_summary_ts) < self._config.summary_cooldown_sec
                ):
                    self._stop_event.wait(0.05)
                    continue

                summary = " ".join(self._summary_fn(context).split())
                if not summary:
                    self._last_summarized_version = version
                    self._last_summary_ts = now
                    self._stop_event.wait(0.05)
                    continue

                with self._lock:
                    if (
                        version <= self._last_summarized_version
                    ):
                        should_publish = False
                    else:
                        self._clipboard_pending = True
                        self._last_summarized_version = version
                        self._last_summary_ts = now
                        should_publish = True
                if not should_publish:
                    self._stop_event.wait(0.05)
                    continue
                self._clipboard_ops.put(("set", summary))
        except Exception as exc:
            self._record_error(exc)
            self._stop_event.set()

    def _create_hotkey_listener(self):
        if self._running_on_linux_x11():
            try:
                self._setup_x11_output_backend()
                self._load_x11_hotkey_vks()
                device_id = self._resolve_xinput_keyboard_device_id()
                return _XInputListener(
                    trigger_fn=self._request_paste,
                    error_fn=self._record_error,
                    trigger_keycodes=self._trigger_vks,
                    modifier_keycodes=self._modifier_vks,
                    device_id=device_id,
                )
            except Exception:
                self._trigger_vks = set()
                self._modifier_vks = set()

        try:
            from pynput import keyboard
        except ImportError as exc:
            raise RuntimeError(
                "El feeder de portapapeles requiere `pynput` para escuchar la tecla de pegado dedicada."
            ) from exc

        self._keyboard_module = keyboard
        ctrl_pressed = {"value": False}

        def on_press(key) -> None:
            if key in {keyboard.Key.ctrl, keyboard.Key.ctrl_l, keyboard.Key.ctrl_r}:
                ctrl_pressed["value"] = True

        def on_release(key) -> None:
            char = getattr(key, "char", None)
            vk = getattr(key, "vk", None)
            if key in {keyboard.Key.ctrl, keyboard.Key.ctrl_l, keyboard.Key.ctrl_r}:
                ctrl_pressed["value"] = False
                return
            if ctrl_pressed["value"] and (
                (char is not None and char.lower() == "v")
                or (vk is not None and vk in self._trigger_vks)
            ):
                self._request_paste()

        return keyboard.Listener(on_press=on_press, on_release=on_release)

    def _request_paste(self) -> None:
        now = time.monotonic()
        with self._lock:
            if (now - self._last_paste_request_ts) < self._config.trigger_cooldown_sec:
                return
            self._last_paste_request_ts = now
            self._paste_requested = True

    def _record_error(self, exc: Exception) -> None:
        with self._error_lock:
            self._last_error = exc

    @staticmethod
    def _running_on_linux_x11() -> bool:
        return sys.platform.startswith("linux") and os.environ.get("XDG_SESSION_TYPE", "").lower() == "x11"

    def _setup_x11_output_backend(self) -> None:
        if self._x11_output_display is not None:
            return

        from Xlib import display

        output_display = display.Display()
        self._x11_output_display = output_display

    def _load_x11_hotkey_vks(self) -> None:
        display = self._x11_output_display
        if display is None:
            return

        from Xlib import XK

        trigger_vks: set[int] = set()
        for keysym_name in ("v", "V"):
            keycode = display.keysym_to_keycode(XK.string_to_keysym(keysym_name))
            if keycode:
                trigger_vks.add(int(keycode))
        self._trigger_vks = trigger_vks
        modifier_vks: set[int] = set()
        for keysym_name in ("Control_L", "Control_R"):
            keycode = display.keysym_to_keycode(XK.string_to_keysym(keysym_name))
            if keycode:
                modifier_vks.add(int(keycode))
        self._modifier_vks = modifier_vks

    @staticmethod
    def _resolve_xinput_keyboard_device_id() -> int:
        executable = shutil.which("xinput")
        if not executable:
            raise RuntimeError("No se encontro `xinput`.")

        result = subprocess.run(
            [executable, "list", "--id-only", "Virtual core keyboard"],
            capture_output=True,
            text=True,
            check=True,
        )
        value = result.stdout.strip()
        if not value:
            raise RuntimeError("No se pudo resolver el id de `Virtual core keyboard`.")
        return int(value.splitlines()[0].strip())

    @staticmethod
    def _create_clipboard_root():
        try:
            import tkinter as tk
        except ImportError as exc:
            raise RuntimeError(
                "No se pudo inicializar el portapapeles: tkinter no esta disponible."
            ) from exc

        root = tk.Tk()
        root.withdraw()
        root.update()
        return root

    def _set_clipboard(self, text: str) -> None:
        if self._root is None:
            return
        self._root.clipboard_clear()
        self._root.clipboard_append(text)
        self._root.update()

    def _clear_clipboard(self) -> None:
        if self._root is None:
            return
        self._root.clipboard_clear()
        self._root.update()

    def _get_clipboard_text(self) -> str:
        if self._root is None:
            return ""
        try:
            value = self._root.clipboard_get()
        except Exception:
            return ""
        return str(value)

    @classmethod
    def _normalize_for_dedupe(cls, text: str) -> str:
        compact = cls._WS_PATTERN.sub(" ", text.strip().lower())
        compact = cls._NON_ALNUM_PATTERN.sub("", compact)
        return compact

    def _merge_caption(self, text: str) -> str:
        cleaned = self._WS_PATTERN.sub(" ", text.strip())
        if len(cleaned) < 2:
            return ""

        normalized = self._normalize_for_dedupe(cleaned)
        if len(normalized) < 2:
            return ""

        with self._lock:
            previous_visible = self._last_visible_text
            consumed_visible = self._consumed_visible_text
            self._last_visible_text = cleaned
            current_segment = self._segment_context

        novel = self._extract_novel_transition(
            previous_visible=previous_visible,
            consumed_visible=consumed_visible,
            current_visible=cleaned,
        )
        if not novel:
            return ""

        novel_norm = self._normalize_for_dedupe(novel)
        if len(novel_norm) < 2:
            return ""

        with self._lock:
            if novel_norm in self._recent_norm:
                return ""
            self._recent_norm.append(novel_norm)

        prefix = ""
        if current_segment and not current_segment.endswith(" "):
            prefix = " "
        return f"{prefix}{novel.strip()} "

    def _extract_novel_transition(
        self,
        *,
        previous_visible: str,
        consumed_visible: str,
        current_visible: str,
    ) -> str:
        current = current_visible.strip()
        if not current:
            return ""
        current_tokens = current.split()
        if not current_tokens:
            return ""

        normalized_current = self._normalize_tokens(current_tokens)
        if not normalized_current:
            return ""

        best_overlap = 0
        for reference in (previous_visible, consumed_visible):
            reference_tokens = reference.strip().split()
            if not reference_tokens:
                continue
            normalized_reference = self._normalize_tokens(reference_tokens)
            if not normalized_reference:
                continue
            if self._token_subsequence_in(
                needle=normalized_current,
                haystack=normalized_reference,
            ):
                return ""
            best_overlap = max(
                best_overlap,
                self._suffix_prefix_token_overlap(
                    normalized_reference,
                    normalized_current,
                ),
            )

        if best_overlap > 0:
            return " ".join(current_tokens[best_overlap:]).strip()
        return current

    def _suffix_prefix_token_overlap(
        self,
        left_tokens: list[str],
        right_tokens: list[str],
    ) -> int:
        max_len = min(len(left_tokens), len(right_tokens), 40)
        min_len = 1
        for size in range(max_len, min_len - 1, -1):
            if self._token_windows_match(
                left_tokens[-size:],
                right_tokens[:size],
            ):
                return size
        return 0

    @classmethod
    def _token_subsequence_in(cls, *, needle: list[str], haystack: list[str]) -> bool:
        if not needle or len(needle) > len(haystack):
            return False
        limit = len(haystack) - len(needle) + 1
        for start in range(limit):
            if cls._token_windows_match(
                haystack[start : start + len(needle)],
                needle,
            ):
                return True
        return False

    @classmethod
    def _normalize_tokens(cls, tokens: list[str]) -> list[str]:
        normalized: list[str] = []
        for token in tokens:
            compact = cls._normalize_for_dedupe(token)
            if compact:
                normalized.append(compact)
        return normalized

    @classmethod
    def _token_windows_match(
        cls,
        left_tokens: list[str],
        right_tokens: list[str],
    ) -> bool:
        if len(left_tokens) != len(right_tokens) or not left_tokens:
            return False

        ratios = [
            cls._token_similarity(left, right)
            for left, right in zip(left_tokens, right_tokens)
        ]
        average_ratio = sum(ratios) / len(ratios)
        if average_ratio >= 0.94:
            return True
        if len(ratios) >= 4 and average_ratio >= 0.82:
            return True
        if len(ratios) >= 2 and average_ratio >= 0.88:
            return True
        return False

    @staticmethod
    def _token_similarity(left: str, right: str) -> float:
        if left == right:
            return 1.0
        if not left or not right:
            return 0.0
        return SequenceMatcher(None, left, right).ratio()
