from __future__ import annotations

import argparse
import sys
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from live_reply_assistant.capture.chrome_text_bridge import ChromeTextBridgeConfig
from live_reply_assistant.capture.chrome_text_bridge import LiveChromeTextBridge
from live_reply_assistant.config import load_settings
from live_reply_assistant.core.live_cursor_writer import LiveCursorWriter
from live_reply_assistant.core.live_cursor_writer import LiveCursorWriterConfig
from live_reply_assistant.core.realtime_assistant import AssistantResult, RealtimeAssistant
from live_reply_assistant.llm.groq_client import GroqConfig, GroqReplyGenerator
from live_reply_assistant.rag.vector_store import LocalRAGIndex


def _normalize_path(path: str, default_path: str) -> str:
    value = (path or "").strip()
    if not value:
        return default_path
    if not value.startswith("/"):
        return f"/{value}"
    return value


def _create_bridge(settings) -> LiveChromeTextBridge:
    return LiveChromeTextBridge(
        ChromeTextBridgeConfig(
            host=settings.chrome_bridge_host,
            port=max(settings.chrome_bridge_port, 1),
            path=_normalize_path(settings.chrome_bridge_path, "/caption"),
            health_path=_normalize_path(settings.chrome_bridge_health_path, "/health"),
            auth_token=settings.chrome_bridge_token,
            min_chars=max(settings.chrome_bridge_min_chars, 1),
            duplicate_ratio=settings.chrome_bridge_duplicate_ratio,
        )
    )


def _enter_pressed() -> bool:
    if sys.platform == "win32":
        try:
            import msvcrt
        except ImportError:
            return False

        pressed = False
        while msvcrt.kbhit():
            char = msvcrt.getwch()
            if char in ("\r", "\n"):
                pressed = True
        return pressed

    try:
        import select
    except ImportError:
        return False

    ready, _, _ = select.select([sys.stdin], [], [], 0)
    if not ready:
        return False

    _ = sys.stdin.readline()
    return True


def _render_result(result: AssistantResult, *, suggestions_only: bool = False) -> None:
    ts = datetime.fromtimestamp(result.generated_at).strftime("%H:%M:%S")
    print("\n" + "=" * 84)
    if suggestions_only:
        print(f"[{ts}] RESPUESTAS SUGERIDAS")
    else:
        print(f"[{ts}] NUEVAS SUGERENCIAS")
    print("-" * 84)

    if suggestions_only:
        for idx, option in enumerate(result.suggestions, start=1):
            print(f"{idx}. {option}")
        print("=" * 84 + "\n")
        return

    print("Contexto reciente detectado:")
    print(result.live_context)
    print("-" * 84)

    print("Fuentes RAG:")
    if result.sources:
        for idx, source in enumerate(result.sources, start=1):
            print(f"{idx}. score={source.score:.3f} | {source.source}")
    else:
        print("Sin fuentes recuperadas.")

    print("-" * 84)
    print("Respuestas sugeridas en ingles:")
    for idx, option in enumerate(result.suggestions, start=1):
        print(f"{idx}. {option}")
    print("=" * 84 + "\n")


def _run_livecursor_mode(settings, *, start_delay_sec: float = 5.0) -> int:
    try:
        capture_source = _create_bridge(settings)
    except Exception as exc:
        print(f"Error configurando bridge de Chrome: {exc}")
        return 1

    writer_config = LiveCursorWriterConfig(
        initial_delay_sec=0.0,
        max_context_chars=max(settings.context_window_chars * 8, 6000),
    )
    writer = LiveCursorWriter(writer_config)

    def _on_text(text: str, _ts: float) -> None:
        writer.enqueue(text)

    wait_seconds = max(int(round(start_delay_sec)), 0)
    if wait_seconds > 0:
        print("Modo --livecursor: coloca el cursor en el campo de escritura.")
        for remaining in range(wait_seconds, 0, -1):
            print(
                f"\rIniciando bridge en {remaining} segundo(s)...",
                end="",
                flush=True,
            )
            time.sleep(1.0)
        print("\rIniciando bridge ahora...                      ")

    writer.start()
    capture_source.start(_on_text)

    try:
        while True:
            capture_error = capture_source.pop_error()
            if capture_error is not None:
                print(f"Error en bridge de Chrome: {capture_error}")
                return 1

            writer_error = writer.pop_error()
            if writer_error is not None:
                writer.stop()
                writer = LiveCursorWriter(writer_config)
                writer.start()

            time.sleep(0.05)
    except KeyboardInterrupt:
        pass
    finally:
        capture_source.stop()
        writer.stop()

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Asistente en tiempo real: Chrome text bridge + RAG + Groq."
    )
    parser.add_argument(
        "--style",
        default="professional",
        help="Estilo de respuesta sugerida (professional, casual, concise, etc).",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help=(
            "Muestra solo sugerencias y congela la salida hasta presionar Enter. "
            "El calculo interno de sugerencias sigue activo."
        ),
    )
    parser.add_argument(
        "--livecursor",
        action="store_true",
        help=(
            "Modo silencioso texto->cursor: no imprime en terminal y escribe "
            "automaticamente texto recibido desde Chrome "
            "(con cuenta regresiva inicial de 5s)."
        ),
    )
    args = parser.parse_args()

    if args.live and args.livecursor:
        print("No se puede usar --live y --livecursor al mismo tiempo.")
        return 1

    settings = load_settings()
    if args.livecursor:
        return _run_livecursor_mode(settings, start_delay_sec=5.0)

    rag_index = LocalRAGIndex(
        index_dir=settings.rag_index_dir,
        embedding_model=settings.embedding_model,
    )
    try:
        rag_index.load()
    except Exception as exc:
        print(f"Error cargando indice RAG: {exc}")
        print("Ejecuta antes: python scripts/build_index.py")
        return 1

    try:
        groq_client = GroqReplyGenerator(
            GroqConfig(
                api_key=settings.groq_api_key,
                model=settings.groq_model,
                temperature=settings.groq_temperature,
                max_tokens=settings.groq_max_tokens,
                min_words_per_option=settings.reply_min_words,
                max_words_per_option=settings.reply_max_words,
                max_chunks_in_prompt=settings.groq_max_chunks_in_prompt,
                max_chars_per_chunk=settings.groq_max_chars_per_chunk,
            )
        )
    except Exception as exc:
        print(f"Error de configuracion Groq: {exc}")
        print("Completa GROQ_API_KEY en .env")
        return 1

    try:
        capture_source = _create_bridge(settings)
    except Exception as exc:
        print(f"Error configurando bridge de Chrome: {exc}")
        return 1

    assistant = RealtimeAssistant(
        capture_source=capture_source,
        rag_index=rag_index,
        llm_client=groq_client,
        top_k=settings.top_k,
        rag_neighbor_window=settings.rag_neighbor_window,
        rag_max_results=settings.rag_max_results,
        suggestion_interval_sec=settings.suggestion_interval_sec,
        context_window_chars=settings.context_window_chars,
        min_query_chars=settings.min_query_chars,
    )

    bridge_url = (
        f"http://{settings.chrome_bridge_host}:{settings.chrome_bridge_port}"
        f"{_normalize_path(settings.chrome_bridge_path, '/caption')}"
    )
    print("Iniciando captura desde Chrome bridge.")
    print(f"Endpoint bridge: {bridge_url}")
    print(f"Estilo: {args.style}")
    if args.live:
        print("Modo --live activo: se mostraran solo sugerencias.")
        print("Presiona Enter para mostrar la ultima sugerencia calculada.")
    print("Detener con Ctrl + C.\n")

    last_text = ""
    pending_live_result: AssistantResult | None = None
    assistant.start()
    generation_executor = ThreadPoolExecutor(max_workers=1)
    generation_future: Future[AssistantResult | None] | None = None

    try:
        while True:
            if args.live and _enter_pressed() and pending_live_result is not None:
                _render_result(pending_live_result, suggestions_only=True)
                pending_live_result = None

            latest = assistant.latest_caption()
            if latest and latest != last_text:
                if not args.live:
                    stamp = datetime.now().strftime("%H:%M:%S")
                    print(f"[{stamp}] Texto: {latest}")
                last_text = latest

            capture_error = assistant.pop_capture_error()
            if capture_error is not None:
                print(f"\nError en bridge de Chrome: {capture_error}")
                return 1

            if generation_future is None:
                generation_future = generation_executor.submit(
                    assistant.maybe_generate,
                    style=args.style,
                )

            if generation_future.done():
                try:
                    result = generation_future.result()
                except Exception as exc:
                    print(f"\nError generando sugerencias: {exc}")
                    return 1
                finally:
                    generation_future = None

                if result is not None:
                    if args.live:
                        pending_live_result = result
                    else:
                        _render_result(result)

            time.sleep(0.03 if args.live else 0.08)
    except KeyboardInterrupt:
        print("\nDetenido por usuario.")
    except Exception as exc:
        print(f"\nError en tiempo real: {exc}")
        return 1
    finally:
        assistant.stop()
        generation_executor.shutdown(wait=False, cancel_futures=True)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

