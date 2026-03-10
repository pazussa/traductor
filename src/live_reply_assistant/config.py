from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values, load_dotenv


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return int(value)


def _env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return float(value)


@dataclass(slots=True)
class Settings:
    groq_api_key: str
    groq_model: str
    groq_temperature: float
    groq_max_tokens: int
    reply_min_words: int
    reply_max_words: int
    groq_max_chunks_in_prompt: int
    groq_max_chars_per_chunk: int
    chrome_bridge_host: str
    chrome_bridge_port: int
    chrome_bridge_path: str
    chrome_bridge_health_path: str
    chrome_bridge_token: str
    chrome_bridge_min_chars: int
    chrome_bridge_duplicate_ratio: float
    knowledge_base_dir: Path
    rag_index_dir: Path
    embedding_model: str
    top_k: int
    rag_neighbor_window: int
    rag_max_results: int
    chunk_size_words: int
    chunk_overlap_words: int
    suggestion_interval_sec: float
    context_window_chars: int
    min_query_chars: int
    ocr_monitor: int
    ocr_region: str
    ocr_interval_sec: float
    ocr_transcript_interval_sec: float
    transcript_delay_sec: float


def load_settings(env_file: str | None = None) -> Settings:
    # Some editors on Windows save .env with UTF-8 BOM; read with utf-8-sig first.
    env_path = Path(env_file) if env_file else Path(".env")
    if env_path.exists():
        parsed = dotenv_values(env_path, encoding="utf-8-sig")
        for key, value in parsed.items():
            if key and value is not None and key not in os.environ:
                os.environ[key] = value

    # Keep normal dotenv loading for compatibility with other dotenv features.
    if env_file:
        load_dotenv(env_file, override=False)
    else:
        load_dotenv(override=False)

    return Settings(
        groq_api_key=os.getenv("GROQ_API_KEY", "").strip(),
        groq_model=os.getenv("GROQ_MODEL", "llama-3.1-8b-instant").strip(),
        groq_temperature=_env_float("GROQ_TEMPERATURE", 0.34),
        groq_max_tokens=_env_int("GROQ_MAX_TOKENS", 520),
        reply_min_words=_env_int("REPLY_MIN_WORDS", 28),
        reply_max_words=_env_int("REPLY_MAX_WORDS", 60),
        groq_max_chunks_in_prompt=_env_int("GROQ_MAX_CHUNKS_IN_PROMPT", 8),
        groq_max_chars_per_chunk=_env_int("GROQ_MAX_CHARS_PER_CHUNK", 1400),
        chrome_bridge_host=os.getenv("CHROME_BRIDGE_HOST", "127.0.0.1").strip(),
        chrome_bridge_port=_env_int("CHROME_BRIDGE_PORT", 8765),
        chrome_bridge_path=os.getenv("CHROME_BRIDGE_PATH", "/caption").strip(),
        chrome_bridge_health_path=os.getenv(
            "CHROME_BRIDGE_HEALTH_PATH", "/health"
        ).strip(),
        chrome_bridge_token=os.getenv("CHROME_BRIDGE_TOKEN", "").strip(),
        chrome_bridge_min_chars=_env_int("CHROME_BRIDGE_MIN_CHARS", 8),
        chrome_bridge_duplicate_ratio=_env_float(
            "CHROME_BRIDGE_DUPLICATE_RATIO", 0.93
        ),
        knowledge_base_dir=Path(os.getenv("KNOWLEDGE_BASE_DIR", "knowledge_base")),
        rag_index_dir=Path(os.getenv("RAG_INDEX_DIR", "data/index")),
        embedding_model=os.getenv(
            "EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2"
        ).strip(),
        top_k=_env_int("TOP_K", 4),
        rag_neighbor_window=_env_int("RAG_NEIGHBOR_WINDOW", 1),
        rag_max_results=_env_int("RAG_MAX_RESULTS", 10),
        chunk_size_words=_env_int("CHUNK_SIZE_WORDS", 260),
        chunk_overlap_words=_env_int("CHUNK_OVERLAP_WORDS", 60),
        suggestion_interval_sec=_env_float("SUGGESTION_INTERVAL_SEC", 1.8),
        context_window_chars=_env_int("CONTEXT_WINDOW_CHARS", 1400),
        min_query_chars=_env_int("MIN_QUERY_CHARS", 25),
        ocr_monitor=_env_int("OCR_MONITOR", 1),
        ocr_region=os.getenv("OCR_REGION", "").strip(),
        ocr_interval_sec=_env_float("OCR_INTERVAL_SEC", 0.32),
        ocr_transcript_interval_sec=_env_float("OCR_TRANSCRIPT_INTERVAL_SEC", 0.18),
        transcript_delay_sec=_env_float("TRANSCRIPT_DELAY_SEC", 5.0),
    )


def persist_env_values(
    updates: dict[str, str],
    *,
    env_file: str | None = None,
) -> None:
    env_path = Path(env_file) if env_file else Path(".env")
    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8").splitlines()
    else:
        lines = []

    consumed = set()
    rendered: list[str] = []
    for line in lines:
        if "=" not in line or line.lstrip().startswith("#"):
            rendered.append(line)
            continue

        key, _, _ = line.partition("=")
        key = key.strip()
        if key in updates:
            rendered.append(f"{key}={updates[key]}")
            consumed.add(key)
        else:
            rendered.append(line)

    for key, value in updates.items():
        if key not in consumed:
            rendered.append(f"{key}={value}")

    payload = "\n".join(rendered).rstrip() + "\n"
    env_path.write_text(payload, encoding="utf-8")
