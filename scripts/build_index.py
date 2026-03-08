from __future__ import annotations

import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from live_reply_assistant.config import load_settings
from live_reply_assistant.rag.vector_store import LocalRAGIndex


def main() -> int:
    settings = load_settings()

    rag_index = LocalRAGIndex(
        index_dir=settings.rag_index_dir,
        embedding_model=settings.embedding_model,
    )

    print("Construyendo indice RAG...")
    print(f"- Fuente documentos: {settings.knowledge_base_dir.resolve()}")
    print(f"- Destino indice: {settings.rag_index_dir.resolve()}")
    print(f"- Embedding model: {settings.embedding_model}")

    try:
        chunk_count = rag_index.build(
            settings.knowledge_base_dir,
            chunk_size_words=settings.chunk_size_words,
            chunk_overlap_words=settings.chunk_overlap_words,
        )
    except Exception as exc:
        print(f"\nError al construir el indice: {exc}")
        return 1

    print(f"\nIndice creado correctamente. Chunks: {chunk_count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

