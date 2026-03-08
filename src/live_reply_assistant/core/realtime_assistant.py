from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from collections import deque
from dataclasses import dataclass
from typing import Protocol

from live_reply_assistant.llm.groq_client import GroqReplyGenerator
from live_reply_assistant.rag.vector_store import LocalRAGIndex, RetrievedChunk


@dataclass(slots=True)
class AssistantResult:
    generated_at: float
    live_context: str
    sources: list[RetrievedChunk]
    suggestions: list[str]


class LiveTextCapture(Protocol):
    def start(self, callback: Callable[[str, float], None]) -> None: ...

    def stop(self) -> None: ...

    def pop_error(self) -> Exception | None: ...


class CaptionBuffer:
    def __init__(self, max_items: int = 80) -> None:
        self._entries: deque[tuple[float, str]] = deque(maxlen=max_items)
        self._version = 0
        self._lock = threading.Lock()

    def add(self, text: str, ts: float) -> None:
        with self._lock:
            self._entries.append((ts, text))
            self._version += 1

    def snapshot(self, max_chars: int) -> tuple[str, int]:
        with self._lock:
            version = self._version
            if not self._entries:
                return "", version

            merged = " ".join(text for _, text in self._entries)
            if len(merged) > max_chars:
                merged = merged[-max_chars:]
            return merged.strip(), version

    def latest(self) -> str:
        with self._lock:
            if not self._entries:
                return ""
            return self._entries[-1][1]


class RealtimeAssistant:
    _QUESTION_PATTERN = re.compile(r"[^.?!\n]{8,220}\?")

    def __init__(
        self,
        *,
        capture_source: LiveTextCapture,
        rag_index: LocalRAGIndex,
        llm_client: GroqReplyGenerator,
        top_k: int,
        rag_neighbor_window: int,
        rag_max_results: int,
        suggestion_interval_sec: float,
        context_window_chars: int,
        min_query_chars: int,
    ) -> None:
        self._capture = capture_source
        self._buffer = CaptionBuffer()
        self._rag_index = rag_index
        self._llm_client = llm_client
        self._top_k = top_k
        self._rag_neighbor_window = max(rag_neighbor_window, 0)
        self._rag_max_results = max(rag_max_results, top_k)
        self._suggestion_interval_sec = suggestion_interval_sec
        self._context_window_chars = context_window_chars
        self._min_query_chars = min_query_chars

        self._last_version_processed = 0
        self._last_generation_ts = 0.0

    def start(self) -> None:
        self._capture.start(self._on_caption)

    def stop(self) -> None:
        self._capture.stop()

    def latest_caption(self) -> str:
        return self._buffer.latest()

    def pop_capture_error(self) -> Exception | None:
        return self._capture.pop_error()

    def maybe_generate(self, style: str) -> AssistantResult | None:
        now = time.time()
        if (now - self._last_generation_ts) < self._suggestion_interval_sec:
            return None

        live_context, version = self._buffer.snapshot(self._context_window_chars)
        if version <= self._last_version_processed:
            return None
        if len(live_context) < self._min_query_chars:
            return None

        retrieval_query = self._build_retrieval_query(live_context)
        sources = self._rag_index.retrieve(
            retrieval_query,
            top_k=self._top_k,
            neighbor_window=self._rag_neighbor_window,
            max_results=self._rag_max_results,
        )
        suggestions = self._llm_client.suggest(
            live_context=live_context,
            retrieved_chunks=sources,
            style=style,
        )

        self._last_version_processed = version
        self._last_generation_ts = now
        return AssistantResult(
            generated_at=now,
            live_context=live_context,
            sources=sources,
            suggestions=suggestions,
        )

    def _on_caption(self, text: str, ts: float) -> None:
        self._buffer.add(text, ts)

    def _build_retrieval_query(self, live_context: str) -> str:
        compact = " ".join(live_context.split())
        if not compact:
            return ""

        question_hits = self._QUESTION_PATTERN.findall(compact)
        if question_hits:
            focused_question = question_hits[-1].strip()
            tail = compact[-280:] if len(compact) > 280 else compact
            if focused_question in tail:
                return tail
            return f"{focused_question} {tail}".strip()

        if len(compact) > 520:
            return compact[-520:]
        return compact
