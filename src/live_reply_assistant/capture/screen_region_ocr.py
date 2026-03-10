from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Callable
from typing import Any

import mss
import numpy as np


CaptionCallback = Callable[[str, float], None]
OCRLine = tuple[str, float, float, float]


@dataclass(slots=True)
class OCRSnapshot:
    lines: tuple[str, ...]
    normalized_lines: tuple[str, ...]
    merged_text: str
    score: float


@dataclass(slots=True)
class ScreenRegionOCRConfig:
    monitor_index: int = 1
    region: tuple[int, int, int, int] | None = None
    interval_sec: float = 0.55
    min_chars: int = 10
    duplicate_ratio: float = 0.93
    languages: tuple[str, ...] = ("en", "es")
    use_gpu: bool = False
    engine: str = "easyocr"
    stable_frames: int = 2
    max_lines: int = 3


class LiveScreenRegionOCR:
    _WS_PATTERN = re.compile(r"\s+")
    _ALNUM_PATTERN = re.compile(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ0-9]")
    _BANNED_PHRASES = (
        "subtitulado instantaneo",
        "subtitulado instantáneo",
    )

    def __init__(self, config: ScreenRegionOCRConfig) -> None:
        self._config = config
        self._callback: CaptionCallback | None = None
        self._callback_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._error_lock = threading.Lock()
        self._last_error: Exception | None = None
        self._ocr_runner: Any | None = None
        self._pending_snapshot: OCRSnapshot | None = None
        self._pending_hits = 0
        self._emitted_snapshot: OCRSnapshot | None = None

    def start(self, callback: CaptionCallback) -> None:
        if self._thread and self._thread.is_alive():
            return
        with self._callback_lock:
            self._callback = callback
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def pop_error(self) -> Exception | None:
        with self._error_lock:
            error = self._last_error
            self._last_error = None
            return error

    def _record_error(self, exc: Exception) -> None:
        with self._error_lock:
            self._last_error = exc

    def _run_loop(self) -> None:
        try:
            self._ocr_runner = self._create_ocr_runner()
            with mss.mss() as sct:
                region = self._resolve_region(sct)
                while not self._stop_event.is_set():
                    frame = np.array(sct.grab(region))[:, :, :3]
                    snapshot = self._extract_snapshot(frame)
                    stable_snapshot = self._stabilize_snapshot(snapshot)
                    if stable_snapshot is not None:
                        callback = None
                        with self._callback_lock:
                            callback = self._callback
                        if callback is not None:
                            callback(stable_snapshot.merged_text, time.time())

                    self._stop_event.wait(max(self._config.interval_sec, 0.2))
        except Exception as exc:
            self._record_error(exc)
            self._stop_event.set()

    def _create_ocr_runner(self) -> Any:
        engine = self._config.engine.strip().lower()
        if engine == "easyocr":
            from easyocr import Reader

            return Reader(list(self._config.languages), gpu=self._config.use_gpu)

        if engine == "rapidocr":
            from rapidocr_onnxruntime import RapidOCR

            return RapidOCR()

        raise ValueError(f"Motor OCR no soportado: {self._config.engine}")

    def _extract_snapshot(self, frame: np.ndarray) -> OCRSnapshot | None:
        engine = self._config.engine.strip().lower()
        if engine == "easyocr":
            return self._snapshot_from_texts(
                self._read_easyocr_text(self._preprocess_easyocr(frame)),
                score=1.0,
            )

        candidates = [
            self._read_rapidocr_lines(self._preprocess_rapidocr_gray(frame)),
            self._read_rapidocr_lines(self._preprocess_rapidocr_contrast(frame)),
            self._read_rapidocr_lines(self._preprocess_rapidocr_binary(frame)),
            self._read_rapidocr_lines(self._preprocess_rapidocr_color(frame)),
        ]
        best_lines = max(candidates, key=self._score_ocr_lines, default=[])
        return self._snapshot_from_lines(best_lines)

    def _read_easyocr_text(self, image: np.ndarray) -> list[str]:
        assert self._ocr_runner is not None
        return list(
            self._ocr_runner.readtext(
                image,
                detail=0,
                paragraph=True,
            )
        )

    def _read_rapidocr_lines(self, image: np.ndarray) -> list[OCRLine]:
        assert self._ocr_runner is not None
        results, _ = self._ocr_runner(image, use_cls=False)
        if not results:
            return []

        parsed: list[OCRLine] = []
        for item in results:
            if len(item) < 2:
                continue
            text = self._WS_PATTERN.sub(" ", str(item[1]).strip())
            if not text:
                continue
            score = float(item[2]) if len(item) >= 3 else 0.0
            box = item[0] if item else []
            top = float(min((point[1] for point in box), default=0.0))
            left = float(min((point[0] for point in box), default=0.0))
            if not self._is_plausible_rapidocr_line(text, score):
                continue
            parsed.append((text, score, top, left))

        parsed.sort(key=lambda item: (item[2], item[3]))
        return self._merge_rapidocr_segments(parsed)

    def _score_ocr_lines(self, lines: list[OCRLine]) -> float:
        total = 0.0
        for text, score, _top, _left in lines:
            latin_chars = len(re.findall(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ0-9]", text))
            word_bonus = min(len(text.split()), 10) * 1.6
            total += (latin_chars * max(score, 0.1)) + word_bonus
            total -= self._ocr_noise_penalty(text)
        return total

    def _is_plausible_rapidocr_line(self, text: str, score: float) -> bool:
        if score < 0.43:
            return False
        if len(text) < 3:
            return False
        lowered = text.lower()
        if any(phrase in lowered for phrase in self._BANNED_PHRASES):
            return False
        latin_chars = len(re.findall(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ0-9]", text))
        if latin_chars < 3:
            return False
        if latin_chars / max(len(text), 1) < 0.45:
            return False
        return True

    def _resolve_region(self, sct: mss.mss) -> dict[str, int]:
        if self._config.region is not None:
            left, top, width, height = self._config.region
            return {
                "left": max(int(left), 0),
                "top": max(int(top), 0),
                "width": max(int(width), 1),
                "height": max(int(height), 1),
            }

        monitors = sct.monitors
        monitor_idx = self._config.monitor_index
        if monitor_idx < 1 or monitor_idx >= len(monitors):
            monitor_idx = 1

        monitor = monitors[monitor_idx]
        width = int(monitor["width"])
        height = int(monitor["height"])
        left = int(monitor["left"])
        top = int(monitor["top"])

        # Default OCR window: lower-center area where captions usually appear.
        region_left = left + int(width * 0.10)
        region_top = top + int(height * 0.62)
        region_width = int(width * 0.80)
        region_height = int(height * 0.30)
        return {
            "left": region_left,
            "top": region_top,
            "width": max(region_width, 1),
            "height": max(region_height, 1),
        }

    @staticmethod
    def _preprocess_easyocr(frame_bgr: np.ndarray) -> np.ndarray:
        gray = LiveScreenRegionOCR._grayscale(frame_bgr)
        p10 = float(np.percentile(gray, 10))
        p90 = float(np.percentile(gray, 90))
        span = max(p90 - p10, 1.0)
        stretched = np.clip(
            ((gray.astype(np.int16) - int(p10)) * 255) // max(int(span), 1),
            0,
            255,
        ).astype(np.uint8)
        thresholded = np.where(stretched > 150, 255, 0).astype(np.uint8)

        # 2x upscaling helps OCR on small caption fonts.
        return np.repeat(np.repeat(thresholded, 2, axis=0), 2, axis=1)

    @staticmethod
    def _preprocess_rapidocr_gray(frame_bgr: np.ndarray) -> np.ndarray:
        gray = LiveScreenRegionOCR._crop_to_text_band(
            LiveScreenRegionOCR._grayscale(frame_bgr)
        )
        return np.repeat(np.repeat(gray, 2, axis=0), 2, axis=1)

    @staticmethod
    def _preprocess_rapidocr_contrast(frame_bgr: np.ndarray) -> np.ndarray:
        gray = LiveScreenRegionOCR._crop_to_text_band(
            LiveScreenRegionOCR._grayscale(frame_bgr)
        )
        stretched = LiveScreenRegionOCR._contrast_stretch(gray)
        return np.repeat(np.repeat(stretched, 2, axis=0), 2, axis=1)

    @staticmethod
    def _preprocess_rapidocr_binary(frame_bgr: np.ndarray) -> np.ndarray:
        gray = LiveScreenRegionOCR._crop_to_text_band(
            LiveScreenRegionOCR._grayscale(frame_bgr)
        )
        stretched = LiveScreenRegionOCR._contrast_stretch(gray)
        threshold = max(int(np.percentile(stretched, 84)), 150)
        binary = np.where(stretched >= threshold, 255, 0).astype(np.uint8)
        return np.repeat(np.repeat(binary, 2, axis=0), 2, axis=1)

    @staticmethod
    def _preprocess_rapidocr_color(frame_bgr: np.ndarray) -> np.ndarray:
        cropped = LiveScreenRegionOCR._crop_to_text_band(frame_bgr)
        return np.repeat(np.repeat(cropped, 2, axis=0), 2, axis=1)

    @staticmethod
    def _grayscale(frame_bgr: np.ndarray) -> np.ndarray:
        frame_u16 = frame_bgr.astype(np.uint16)
        return (
            (
                (frame_u16[:, :, 0] * 29)
                + (frame_u16[:, :, 1] * 150)
                + (frame_u16[:, :, 2] * 77)
            )
            >> 8
        ).astype(np.uint8)

    @staticmethod
    def _contrast_stretch(gray: np.ndarray) -> np.ndarray:
        if gray.size == 0:
            return gray
        p8 = float(np.percentile(gray, 8))
        p96 = float(np.percentile(gray, 96))
        span = max(p96 - p8, 1.0)
        return np.clip(
            ((gray.astype(np.int16) - int(p8)) * 255) // max(int(span), 1),
            0,
            255,
        ).astype(np.uint8)

    @staticmethod
    def _crop_to_text_band(image: np.ndarray) -> np.ndarray:
        if image.size == 0:
            return image

        gray = image if image.ndim == 2 else LiveScreenRegionOCR._grayscale(image)
        stretched = LiveScreenRegionOCR._contrast_stretch(gray)
        threshold = max(int(np.percentile(stretched, 82)), 145)
        mask = stretched >= threshold
        row_density = mask.mean(axis=1)
        col_density = mask.mean(axis=0)

        row_idx = np.flatnonzero(row_density >= 0.015)
        col_idx = np.flatnonzero(col_density >= 0.01)
        if row_idx.size < 4 or col_idx.size < 8:
            return image

        top = max(int(row_idx[0]) - 6, 0)
        bottom = min(int(row_idx[-1]) + 7, image.shape[0])
        left = max(int(col_idx[0]) - 10, 0)
        right = min(int(col_idx[-1]) + 11, image.shape[1])
        if (bottom - top) < 12 or (right - left) < 24:
            return image
        return image[top:bottom, left:right, ...]

    def _clean_text(self, raw: str) -> str:
        compact = self._WS_PATTERN.sub(" ", raw.strip())
        if len(compact) < self._config.min_chars:
            return ""
        lowered = compact.lower()
        if any(phrase in lowered for phrase in self._BANNED_PHRASES):
            return ""
        if self._ALNUM_PATTERN.search(compact) is None:
            return ""
        return compact

    def _clean_line_text(self, raw: str) -> str:
        compact = self._WS_PATTERN.sub(" ", raw.strip())
        if len(compact) < 2:
            return ""
        if self._ALNUM_PATTERN.search(compact) is None:
            return ""
        return compact

    @staticmethod
    def _ocr_noise_penalty(text: str) -> float:
        penalty = 0.0
        for token in text.split():
            letters = re.sub(r"[^A-Za-zÁÉÍÓÚÜÑáéíóúüñ]", "", token)
            if len(letters) >= 11:
                vowel_count = len(re.findall(r"[AEIOUYÁÉÍÓÚÜaeiouyáéíóúü]", letters))
                if vowel_count <= 2:
                    penalty += 4.0
            if re.search(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]{6,}[0-9]", token):
                penalty += 2.0
            if re.search(r"[0-9][A-Za-zÁÉÍÓÚÜÑáéíóúüñ]{6,}", token):
                penalty += 2.0
        return penalty

    def _merge_rapidocr_segments(self, lines: list[OCRLine]) -> list[OCRLine]:
        if not lines:
            return []

        merged: list[OCRLine] = []
        group: list[OCRLine] = [lines[0]]
        for item in lines[1:]:
            if abs(item[2] - group[-1][2]) <= 18.0:
                group.append(item)
                continue
            merged.append(self._merge_rapidocr_group(group))
            group = [item]
        merged.append(self._merge_rapidocr_group(group))
        return merged[-max(self._config.max_lines, 1) :]

    def _merge_rapidocr_group(self, group: list[OCRLine]) -> OCRLine:
        ordered = sorted(group, key=lambda item: item[3])
        parts: list[str] = []
        scores: list[float] = []
        for text, score, _top, _left in ordered:
            cleaned = self._clean_line_text(text)
            if not cleaned:
                continue
            if parts:
                previous = self._normalize(parts[-1])
                current = self._normalize(cleaned)
                if current == previous:
                    continue
            parts.append(cleaned)
            scores.append(score)

        merged_text = " ".join(parts).strip()
        if not merged_text:
            merged_text = ordered[0][0]
        avg_score = sum(scores) / len(scores) if scores else ordered[0][1]
        avg_top = sum(item[2] for item in ordered) / max(len(ordered), 1)
        min_left = min(item[3] for item in ordered)
        return (merged_text, avg_score, avg_top, min_left)

    def _snapshot_from_lines(self, lines: list[OCRLine]) -> OCRSnapshot | None:
        texts = [line[0] for line in lines]
        score = self._score_ocr_lines(lines)
        return self._snapshot_from_texts(texts, score=score)

    def _snapshot_from_texts(self, texts: list[str], *, score: float) -> OCRSnapshot | None:
        cleaned_lines: list[str] = []
        normalized_lines: list[str] = []
        for text in texts[-max(self._config.max_lines, 1) :]:
            cleaned = self._clean_line_text(text)
            if not cleaned:
                continue
            normalized = self._normalize(cleaned)
            if len(normalized) < 2:
                continue
            cleaned_lines.append(cleaned)
            normalized_lines.append(normalized)

        if not cleaned_lines:
            return None

        merged_text = self._clean_text(" ".join(cleaned_lines))
        if not merged_text:
            return None

        return OCRSnapshot(
            lines=tuple(cleaned_lines),
            normalized_lines=tuple(normalized_lines),
            merged_text=merged_text,
            score=score,
        )

    def _stabilize_snapshot(self, snapshot: OCRSnapshot | None) -> OCRSnapshot | None:
        if snapshot is None:
            self._pending_snapshot = None
            self._pending_hits = 0
            return None

        if self._pending_snapshot and self._snapshots_similar(
            self._pending_snapshot,
            snapshot,
            threshold=0.74,
        ):
            self._pending_hits += 1
            if snapshot.score >= self._pending_snapshot.score:
                self._pending_snapshot = snapshot
        else:
            self._pending_snapshot = snapshot
            self._pending_hits = 1

        if self._pending_hits < max(self._config.stable_frames, 1):
            return None

        candidate = self._pending_snapshot
        if candidate is None:
            return None

        if self._emitted_snapshot and self._snapshots_similar(
            self._emitted_snapshot,
            candidate,
            threshold=self._config.duplicate_ratio,
        ):
            return None

        self._emitted_snapshot = candidate
        return candidate

    def _snapshots_similar(
        self,
        left: OCRSnapshot,
        right: OCRSnapshot,
        *,
        threshold: float,
    ) -> bool:
        joined_left = "\n".join(left.normalized_lines)
        joined_right = "\n".join(right.normalized_lines)
        joined_ratio = SequenceMatcher(None, joined_left, joined_right).ratio()
        if joined_ratio >= threshold:
            return True

        if len(left.normalized_lines) != len(right.normalized_lines):
            return False

        ratios = [
            SequenceMatcher(None, left_line, right_line).ratio()
            for left_line, right_line in zip(left.normalized_lines, right.normalized_lines)
        ]
        return bool(ratios) and (sum(ratios) / len(ratios)) >= threshold

    @classmethod
    def _normalize(cls, text: str) -> str:
        compact = cls._WS_PATTERN.sub(" ", text.lower().strip())
        compact = re.sub(r"[^\w\s]", "", compact)
        return compact
