from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class Chunk:
    text: str
    source: str
    chunk_id: str


def chunk_words(
    text: str,
    *,
    source: str,
    chunk_size_words: int = 260,
    chunk_overlap_words: int = 60,
) -> list[Chunk]:
    words = text.split()
    if not words:
        return []

    step = max(chunk_size_words - chunk_overlap_words, 1)
    chunks: list[Chunk] = []

    cursor = 0
    idx = 0
    while cursor < len(words):
        window = words[cursor : cursor + chunk_size_words]
        chunk_text = " ".join(window).strip()
        if chunk_text:
            chunks.append(
                Chunk(
                    text=chunk_text,
                    source=source,
                    chunk_id=f"{source}::chunk_{idx}",
                )
            )
            idx += 1
        cursor += step

    return chunks

