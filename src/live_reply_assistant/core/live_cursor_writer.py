from __future__ import annotations

import ctypes
import os
import re
import sys
import threading
import time
import unicodedata
from collections import deque
from dataclasses import dataclass
from queue import Empty, Queue


if sys.platform == "win32":
    from ctypes import wintypes

    ULONG_PTR = getattr(wintypes, "ULONG_PTR", wintypes.WPARAM)

    INPUT_KEYBOARD = 1
    KEYEVENTF_KEYUP = 0x0002
    KEYEVENTF_UNICODE = 0x0004
    VK_CONTROL = 0x11
    VK_V = 0x56

    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = (
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        )

    class INPUT_UNION(ctypes.Union):
        _fields_ = (("ki", KEYBDINPUT),)

    class INPUT(ctypes.Structure):
        _fields_ = (
            ("type", wintypes.DWORD),
            ("union", INPUT_UNION),
        )

    class GUITHREADINFO(ctypes.Structure):
        _fields_ = (
            ("cbSize", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("hwndActive", wintypes.HWND),
            ("hwndFocus", wintypes.HWND),
            ("hwndCapture", wintypes.HWND),
            ("hwndMenuOwner", wintypes.HWND),
            ("hwndMoveSize", wintypes.HWND),
            ("hwndCaret", wintypes.HWND),
            ("rcCaret", wintypes.RECT),
        )

    LPINPUT = ctypes.POINTER(INPUT)

    USER32 = ctypes.WinDLL("user32", use_last_error=True)
    KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)

    USER32.SendInput.argtypes = (wintypes.UINT, LPINPUT, ctypes.c_int)
    USER32.SendInput.restype = wintypes.UINT

    USER32.GetForegroundWindow.argtypes = ()
    USER32.GetForegroundWindow.restype = wintypes.HWND
    USER32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    USER32.GetWindowThreadProcessId.restype = wintypes.DWORD
    USER32.GetGUIThreadInfo.argtypes = (wintypes.DWORD, ctypes.POINTER(GUITHREADINFO))
    USER32.GetGUIThreadInfo.restype = wintypes.BOOL
    USER32.IsChild.argtypes = (wintypes.HWND, wintypes.HWND)
    USER32.IsChild.restype = wintypes.BOOL

    USER32.OpenClipboard.argtypes = (wintypes.HWND,)
    USER32.OpenClipboard.restype = wintypes.BOOL
    USER32.CloseClipboard.argtypes = ()
    USER32.CloseClipboard.restype = wintypes.BOOL
    USER32.EmptyClipboard.argtypes = ()
    USER32.EmptyClipboard.restype = wintypes.BOOL
    USER32.SetClipboardData.argtypes = (wintypes.UINT, wintypes.HANDLE)
    USER32.SetClipboardData.restype = wintypes.HANDLE

    KERNEL32.GlobalAlloc.argtypes = (wintypes.UINT, ctypes.c_size_t)
    KERNEL32.GlobalAlloc.restype = wintypes.HGLOBAL
    KERNEL32.GlobalLock.argtypes = (wintypes.HGLOBAL,)
    KERNEL32.GlobalLock.restype = ctypes.c_void_p
    KERNEL32.GlobalUnlock.argtypes = (wintypes.HGLOBAL,)
    KERNEL32.GlobalUnlock.restype = wintypes.BOOL
    KERNEL32.GlobalFree.argtypes = (wintypes.HGLOBAL,)
    KERNEL32.GlobalFree.restype = wintypes.HGLOBAL
    KERNEL32.GetConsoleWindow.argtypes = ()
    KERNEL32.GetConsoleWindow.restype = wintypes.HWND


@dataclass(slots=True)
class LiveCursorWriterConfig:
    initial_delay_sec: float = 0.0
    min_overlap_chars: int = 12
    max_context_chars: int = 8000
    dedupe_window: int = 30
    max_sendinput_batch: int = 320
    max_consecutive_failures_before_error: int = 120


class LiveCursorWriter:
    _WS_PATTERN = re.compile(r"\s+")
    _NON_ALNUM_PATTERN = re.compile(r"[^\w\s]")

    def __init__(self, config: LiveCursorWriterConfig) -> None:
        self._platform = self._resolve_platform()
        self._x11_controller = None
        if self._platform == "linux_x11":
            try:
                from pynput.keyboard import Controller
            except ImportError as exc:
                raise RuntimeError(
                    "El modo de transcript requiere `pynput` en Linux/X11."
                ) from exc
            self._x11_controller = Controller()

        self._config = config
        self._queue: Queue[str] = Queue()
        self._context = ""
        self._recent_norm: deque[str] = deque(maxlen=max(config.dedupe_window, 6))
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._error_lock = threading.Lock()
        self._last_error: Exception | None = None
        self._consecutive_failures = 0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def enqueue(self, text: str) -> None:
        if text.strip():
            self._queue.put(text)

    def pop_error(self) -> Exception | None:
        with self._error_lock:
            error = self._last_error
            self._last_error = None
            return error

    def _run_loop(self) -> None:
        try:
            if self._config.initial_delay_sec > 0:
                self._stop_event.wait(self._config.initial_delay_sec)

            while not self._stop_event.is_set():
                try:
                    incoming = self._queue.get(timeout=0.05)
                except Empty:
                    continue

                outgoing = self._merge_caption(incoming)
                if not outgoing:
                    continue

                if self._write_to_cursor(outgoing):
                    self._consecutive_failures = 0
                    continue

                self._consecutive_failures += 1
                if (
                    self._consecutive_failures
                    >= self._config.max_consecutive_failures_before_error
                ):
                    raise RuntimeError(
                        "No se pudo escribir en el cursor activo tras multiples intentos."
                    )
        except Exception as exc:
            with self._error_lock:
                self._last_error = exc
            self._stop_event.set()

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
        if normalized in self._recent_norm:
            return ""
        self._recent_norm.append(normalized)

        if not self._context:
            self._context = cleaned
            return f"{cleaned} "

        context_tail = self._context[-max(360, len(cleaned) * 2) :].lower()
        if cleaned.lower() in context_tail:
            return ""

        overlap = self._suffix_prefix_overlap(self._context.lower(), cleaned.lower())
        if overlap >= max(self._config.min_overlap_chars, 6):
            novel = cleaned[overlap:].lstrip()
            if not novel:
                return ""
            prefix = "" if self._context.endswith(" ") else " "
            outgoing = f"{prefix}{novel} "
        else:
            prefix = "" if self._context.endswith(" ") else " "
            outgoing = f"{prefix}{cleaned} "

        self._context += outgoing
        if len(self._context) > self._config.max_context_chars:
            self._context = self._context[-self._config.max_context_chars :]
        return outgoing

    def _suffix_prefix_overlap(self, left: str, right: str) -> int:
        max_len = min(len(left), len(right), 220)
        min_len = max(self._config.min_overlap_chars, 6)
        for size in range(max_len, min_len - 1, -1):
            if left.endswith(right[:size]):
                return size
        return 0

    @staticmethod
    def _utf16_units(text: str) -> list[int]:
        units: list[int] = []
        for ch in text:
            encoded = ch.encode("utf-16-le")
            for idx in range(0, len(encoded), 2):
                units.append(int.from_bytes(encoded[idx : idx + 2], "little"))
        return units

    def _write_to_cursor(self, text: str) -> bool:
        if not text:
            return True

        if self._platform == "win32":
            target = self._get_focus_hwnd()
            if self._focus_on_own_console(target):
                return False

            if self._type_unicode_sendinput(text):
                return True

            if not self._set_clipboard_text(text):
                return False

            return self._paste_with_ctrl_v()

        if self._platform == "linux_x11":
            return self._type_linux_x11(text)

        return False

    @staticmethod
    def _resolve_platform() -> str:
        if sys.platform == "win32":
            return "win32"
        if sys.platform.startswith("linux") and os.getenv("DISPLAY"):
            return "linux_x11"
        raise RuntimeError(
            "El modo transcript solo esta soportado en Windows o Linux/X11."
        )

    def _type_linux_x11(self, text: str) -> bool:
        controller = self._x11_controller
        if controller is None:
            return False

        try:
            if text.isascii():
                controller.type(text)
                return True
        except Exception:
            pass

        try:
            for ch in text:
                controller.type(self._normalize_char_for_x11(ch))
            return True
        except Exception:
            return False

    @staticmethod
    def _normalize_char_for_x11(ch: str) -> str:
        substitutions = {
            "¿": "?",
            "¡": "!",
            "\u2018": "'",
            "\u2019": "'",
            "\u201c": '"',
            "\u201d": '"',
            "\u2013": "-",
            "\u2014": "-",
            "\xa0": " ",
        }
        if ch in substitutions:
            return substitutions[ch]

        if ch.isascii():
            return ch

        normalized = unicodedata.normalize("NFKD", ch)
        ascii_only = normalized.encode("ascii", "ignore").decode("ascii")
        return ascii_only or " "

    def _type_unicode_sendinput(self, text: str) -> bool:
        units = self._utf16_units(text)
        if not units:
            return True

        inputs: list[INPUT] = []
        for unit in units:
            inputs.append(
                INPUT(
                    type=INPUT_KEYBOARD,
                    union=INPUT_UNION(
                        ki=KEYBDINPUT(
                            wVk=0,
                            wScan=unit,
                            dwFlags=KEYEVENTF_UNICODE,
                            time=0,
                            dwExtraInfo=0,
                        )
                    ),
                )
            )
            inputs.append(
                INPUT(
                    type=INPUT_KEYBOARD,
                    union=INPUT_UNION(
                        ki=KEYBDINPUT(
                            wVk=0,
                            wScan=unit,
                            dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP,
                            time=0,
                            dwExtraInfo=0,
                        )
                    ),
                )
            )

        return self._send_inputs_in_batches(inputs)

    def _send_inputs_in_batches(self, inputs: list[INPUT]) -> bool:
        if not inputs:
            return True

        batch_size = max(self._config.max_sendinput_batch, 32)
        offset = 0
        total = len(inputs)
        while offset < total:
            chunk = inputs[offset : offset + batch_size]
            array_type = INPUT * len(chunk)
            array = array_type(*chunk)
            sent = USER32.SendInput(len(chunk), array, ctypes.sizeof(INPUT))
            if sent != len(chunk):
                return False
            offset += len(chunk)
        return True

    def _get_focus_hwnd(self):
        hwnd_fg = USER32.GetForegroundWindow()
        if not hwnd_fg:
            return None

        thread_id = USER32.GetWindowThreadProcessId(hwnd_fg, None)
        if not thread_id:
            return hwnd_fg

        info = GUITHREADINFO()
        info.cbSize = ctypes.sizeof(GUITHREADINFO)
        if USER32.GetGUIThreadInfo(thread_id, ctypes.byref(info)):
            if info.hwndFocus:
                return info.hwndFocus
        return hwnd_fg

    def _focus_on_own_console(self, focus_hwnd) -> bool:
        if not focus_hwnd:
            return False
        console_hwnd = KERNEL32.GetConsoleWindow()
        if not console_hwnd:
            return False
        if focus_hwnd == console_hwnd:
            return True
        return bool(USER32.IsChild(console_hwnd, focus_hwnd))

    def _set_clipboard_text(self, text: str) -> bool:
        payload = (text + "\0").encode("utf-16-le")
        hmem = KERNEL32.GlobalAlloc(GMEM_MOVEABLE, len(payload))
        if not hmem:
            return False

        ptr = KERNEL32.GlobalLock(hmem)
        if not ptr:
            KERNEL32.GlobalFree(hmem)
            return False

        ctypes.memmove(ptr, payload, len(payload))
        KERNEL32.GlobalUnlock(hmem)

        if not USER32.OpenClipboard(None):
            KERNEL32.GlobalFree(hmem)
            return False

        transferred = False
        try:
            if not USER32.EmptyClipboard():
                return False
            if not USER32.SetClipboardData(CF_UNICODETEXT, hmem):
                return False
            transferred = True
            return True
        finally:
            USER32.CloseClipboard()
            if not transferred:
                KERNEL32.GlobalFree(hmem)

    def _paste_with_ctrl_v(self) -> bool:
        time.sleep(0.01)
        inputs = [
            INPUT(
                type=INPUT_KEYBOARD,
                union=INPUT_UNION(
                    ki=KEYBDINPUT(
                        wVk=VK_CONTROL,
                        wScan=0,
                        dwFlags=0,
                        time=0,
                        dwExtraInfo=0,
                    )
                ),
            ),
            INPUT(
                type=INPUT_KEYBOARD,
                union=INPUT_UNION(
                    ki=KEYBDINPUT(
                        wVk=VK_V,
                        wScan=0,
                        dwFlags=0,
                        time=0,
                        dwExtraInfo=0,
                    )
                ),
            ),
            INPUT(
                type=INPUT_KEYBOARD,
                union=INPUT_UNION(
                    ki=KEYBDINPUT(
                        wVk=VK_V,
                        wScan=0,
                        dwFlags=KEYEVENTF_KEYUP,
                        time=0,
                        dwExtraInfo=0,
                    )
                ),
            ),
            INPUT(
                type=INPUT_KEYBOARD,
                union=INPUT_UNION(
                    ki=KEYBDINPUT(
                        wVk=VK_CONTROL,
                        wScan=0,
                        dwFlags=KEYEVENTF_KEYUP,
                        time=0,
                        dwExtraInfo=0,
                    )
                ),
            ),
        ]
        return self._send_inputs_in_batches(inputs)
