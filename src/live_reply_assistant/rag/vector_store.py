from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import faiss
import numpy as np
from sentence_transformers import SentenceTransformer

from .chunking import Chunk, chunk_words
from .documents import load_documents


@dataclass(slots=True)
class RetrievedChunk:
    text: str
    source: str
    score: float
    chunk_id: str


class LocalRAGIndex:
    def __init__(self, index_dir: Path, embedding_model: str) -> None:
        self.index_dir = index_dir
        self.embedding_model = embedding_model
        self.index_file = self.index_dir / "index.faiss"
        self.chunks_file = self.index_dir / "chunks.json"
        self.meta_file = self.index_dir / "meta.json"
        self._embedder: SentenceTransformer | None = None
        self._index: faiss.Index | None = None
        self._chunks: list[Chunk] = []

    def build(
        self,
        knowledge_base_dir: Path,
        *,
        chunk_size_words: int,
        chunk_overlap_words: int,
    ) -> int:
        self.index_dir.mkdir(parents=True, exist_ok=True)
        documents = load_documents(knowledge_base_dir)
        if not documents:
            raise ValueError(
                f"No se encontraron documentos en {knowledge_base_dir.resolve()} "
                "(.txt, .md, .pdf, .docx)."
            )

        chunks: list[Chunk] = []
        for doc in documents:
            source = str(doc.path.resolve())
            chunks.extend(
                chunk_words(
                    doc.text,
                    source=source,
                    chunk_size_words=chunk_size_words,
                    chunk_overlap_words=chunk_overlap_words,
                )
            )

        if not chunks:
            raise ValueError("No fue posible crear chunks a partir de los documentos.")

        embeddings = self._embed_texts([chunk.text for chunk in chunks])
        index = faiss.IndexFlatIP(embeddings.shape[1])
        index.add(embeddings)

        self._index = index
        self._chunks = chunks

        faiss.write_index(index, str(self.index_file))
        self.chunks_file.write_text(
            json.dumps([asdict(chunk) for chunk in chunks], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        self.meta_file.write_text(
            json.dumps(
                {
                    "embedding_model": self.embedding_model,
                    "num_chunks": len(chunks),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        return len(chunks)

    def load(self) -> None:
        if not self.index_file.exists() or not self.chunks_file.exists():
            raise FileNotFoundError(
                f"Indice no encontrado en {self.index_dir.resolve()}. "
                "Ejecuta primero scripts/build_index.py"
            )

        self._index = faiss.read_index(str(self.index_file))
        raw_chunks = json.loads(self.chunks_file.read_text(encoding="utf-8"))
        self._chunks = [Chunk(**chunk) for chunk in raw_chunks]

    def retrieve(
        self,
        query: str,
        top_k: int = 4,
        *,
        neighbor_window: int = 1,
        max_results: int | None = None,
    ) -> list[RetrievedChunk]:
        if not query.strip():
            return []
        if self._index is None or not self._chunks:
            self.load()

        base_k = max(int(top_k), 1)
        query_embedding = self._embed_texts([query])
        scores, indices = self._index.search(query_embedding, base_k)

        candidate_scores: dict[int, float] = {}
        window = max(int(neighbor_window), 0)

        for score, idx in zip(scores[0], indices[0], strict=True):
            if idx < 0 or idx >= len(self._chunks):
                continue
            base_score = float(score)
            self._update_candidate(candidate_scores, idx, base_score)

            if window == 0:
                continue

            center_chunk = self._chunks[idx]
            for distance in range(1, window + 1):
                decay = 0.88**distance
                for direction in (-1, 1):
                    neighbor_idx = idx + (direction * distance)
                    if neighbor_idx < 0 or neighbor_idx >= len(self._chunks):
                        continue
                    neighbor_chunk = self._chunks[neighbor_idx]
                    if neighbor_chunk.source != center_chunk.source:
                        continue
                    self._update_candidate(
                        candidate_scores,
                        neighbor_idx,
                        base_score * decay,
                    )

        if not candidate_scores:
            return []

        ranked_indices = sorted(
            candidate_scores.items(),
            key=lambda item: item[1],
            reverse=True,
        )
        limit = (
            max_results
            if max_results is not None
            else max(base_k * (1 + window), base_k)
        )

        results: list[RetrievedChunk] = []
        for idx, score in ranked_indices[: max(limit, base_k)]:
            chunk = self._chunks[idx]
            results.append(
                RetrievedChunk(
                    text=chunk.text,
                    source=chunk.source,
                    score=float(score),
                    chunk_id=chunk.chunk_id,
                )
            )
        return results

    @staticmethod
    def _update_candidate(
        candidate_scores: dict[int, float],
        idx: int,
        score: float,
    ) -> None:
        current = candidate_scores.get(idx)
        if current is None or score > current:
            candidate_scores[idx] = score

    def _embed_texts(self, texts: list[str]) -> np.ndarray[Any, Any]:
        embedder = self._ensure_embedder()
        vectors = embedder.encode(
            texts,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )
        return np.asarray(vectors, dtype="float32")

    def _ensure_embedder(self) -> SentenceTransformer:
        if self._embedder is None:
            self._embedder = SentenceTransformer(self.embedding_model)
        return self._embedder
