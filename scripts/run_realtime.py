from __future__ import annotations

import argparse
import sys
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from live_reply_assistant.capture.screen_region_ocr import LiveScreenRegionOCR
from live_reply_assistant.capture.screen_region_ocr import ScreenRegionOCRConfig
from live_reply_assistant.config import load_settings
from live_reply_assistant.config import persist_env_values

if TYPE_CHECKING:
    from live_reply_assistant.core.realtime_assistant import AssistantResult


def _normalize_path(path: str, default_path: str) -> str:
    value = (path or "").strip()
    if not value:
        return default_path
    if not value.startswith("/"):
        return f"/{value}"
    return value


def _create_bridge(settings):
    from live_reply_assistant.capture.chrome_text_bridge import ChromeTextBridgeConfig
    from live_reply_assistant.capture.chrome_text_bridge import LiveChromeTextBridge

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


def _parse_ocr_region(raw: str) -> tuple[int, int, int, int] | None:
    value = (raw or "").strip()
    if not value:
        return None

    parts = [part.strip() for part in value.split(",")]
    if len(parts) != 4:
        raise ValueError("Formato invalido para --ocr-region. Usa: left,top,width,height")

    try:
        left, top, width, height = (int(part) for part in parts)
    except ValueError as exc:
        raise ValueError(
            "Valores invalidos para --ocr-region. Deben ser enteros."
        ) from exc

    if width <= 0 or height <= 0:
        raise ValueError("width y height deben ser mayores que cero.")
    return (left, top, width, height)


def _parse_ocr_languages(raw: str) -> tuple[str, ...]:
    values = [part.strip().lower() for part in (raw or "").split(",")]
    languages = tuple(value for value in values if value)
    if not languages:
        return ("en", "es")
    return languages


def _create_ocr_capture(
    *,
    monitor_index: int,
    region_raw: str,
    interval_sec: float,
    min_chars: int,
    duplicate_ratio: float,
    languages_raw: str,
    use_gpu: bool,
    engine: str,
) -> LiveScreenRegionOCR:
    region = _parse_ocr_region(region_raw)
    languages = _parse_ocr_languages(languages_raw)
    return LiveScreenRegionOCR(
        ScreenRegionOCRConfig(
            monitor_index=max(monitor_index, 1),
            region=region,
            interval_sec=max(interval_sec, 0.12),
            min_chars=max(min_chars, 4),
            duplicate_ratio=min(max(duplicate_ratio, 0.80), 0.9999),
            languages=languages,
            use_gpu=use_gpu,
            engine=engine,
        )
    )


def _print_ocr_monitors() -> int:
    try:
        import mss
    except Exception as exc:
        print(f"No fue posible importar mss: {exc}")
        return 1

    try:
        with mss.mss() as sct:
            print("Monitores detectados por mss:")
            for idx, monitor in enumerate(sct.monitors):
                if idx == 0:
                    continue
                print(
                    f"- monitor {idx}: "
                    f"left={monitor['left']}, top={monitor['top']}, "
                    f"width={monitor['width']}, height={monitor['height']}"
                )
    except Exception as exc:
        print(f"No fue posible leer monitores: {exc}")
        return 1

    print("Ejemplo de region manual: --ocr-region 120,540,1120,180")
    return 0


def _select_ocr_region(monitor_index: int) -> tuple[int, int, int, int] | None:
    from live_reply_assistant.capture.screen_region_selector import select_screen_region

    selection = select_screen_region(monitor_index)
    if selection is None:
        return None
    return selection.as_tuple()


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


def _render_result(result, *, suggestions_only: bool = False) -> None:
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


def _resolve_ocr_runtime_args(args, settings, *, transcript_mode: bool) -> None:
    if args.ocr_monitor is None:
        args.ocr_monitor = max(settings.ocr_monitor, 1)

    if not args.ocr_region.strip():
        args.ocr_region = settings.ocr_region

    if args.ocr_interval_sec is None:
        args.ocr_interval_sec = (
            settings.ocr_transcript_interval_sec
            if transcript_mode
            else settings.ocr_interval_sec
        )

    if args.ocr_min_chars is None:
        args.ocr_min_chars = 6 if transcript_mode else 10

    if args.ocr_duplicate_ratio is None:
        args.ocr_duplicate_ratio = 0.97 if transcript_mode else 0.93

    if args.ocr_engine is None:
        args.ocr_engine = "rapidocr" if transcript_mode else "easyocr"


def _store_selected_ocr_region(monitor_index: int, region: tuple[int, int, int, int]) -> str:
    csv_region = ",".join(str(value) for value in region)
    persist_env_values(
        {
            "OCR_MONITOR": str(max(monitor_index, 1)),
            "OCR_REGION": csv_region,
        }
    )
    return csv_region


def _create_capture_source(args, settings):
    if args.capture_source == "chrome":
        return _create_bridge(settings)

    return _create_ocr_capture(
        monitor_index=args.ocr_monitor,
        region_raw=args.ocr_region,
        interval_sec=args.ocr_interval_sec,
        min_chars=args.ocr_min_chars,
        duplicate_ratio=args.ocr_duplicate_ratio,
        languages_raw=args.ocr_languages,
        use_gpu=args.ocr_gpu,
        engine=args.ocr_engine,
    )


def _print_capture_banner(args, settings) -> None:
    if args.capture_source == "chrome":
        bridge_url = (
            f"http://{settings.chrome_bridge_host}:{settings.chrome_bridge_port}"
            f"{_normalize_path(settings.chrome_bridge_path, '/caption')}"
        )
        print("Iniciando captura desde Chrome bridge.")
        print(f"Endpoint bridge: {bridge_url}")
        return

    print("Iniciando captura desde OCR de region de pantalla.")
    if args.ocr_region.strip():
        print(f"Region OCR: {args.ocr_region.strip()}")
    else:
        print("Region OCR: automatica (inferior/central del monitor).")
    print(f"Monitor OCR: {max(args.ocr_monitor, 1)}")
    print(f"Intervalo OCR: {max(args.ocr_interval_sec, 0.12):.2f}s")


def _run_livecursor_mode(settings, *, start_delay_sec: float = 5.0) -> int:
    from live_reply_assistant.core.live_cursor_writer import LiveCursorWriter
    from live_reply_assistant.core.live_cursor_writer import LiveCursorWriterConfig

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


def _run_transcript_mode(args, settings) -> int:
    from live_reply_assistant.llm.groq_client import GroqConfig, GroqReplyGenerator
    from live_reply_assistant.core.live_clipboard_feeder import LiveClipboardFeeder
    from live_reply_assistant.core.live_clipboard_feeder import (
        LiveClipboardFeederConfig,
    )

    summary_window_chars = min(max(settings.context_window_chars, 640), 880)

    try:
        summarizer = GroqReplyGenerator(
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
        print(f"Error configurando LLM para transcript: {exc}")
        print("Completa GROQ_API_KEY en .env")
        return 1

    try:
        capture_source = _create_capture_source(args, settings)
    except Exception as exc:
        print(f"Error configurando captura para transcript: {exc}")
        return 1

    feeder = LiveClipboardFeeder(
        LiveClipboardFeederConfig(
            initial_delay_sec=0.0,
            min_overlap_chars=8,
            max_context_chars=max(summary_window_chars * 3, 2200),
            dedupe_window=48,
            min_summary_chars=max(min(settings.min_query_chars, 12), 10),
            summary_cooldown_sec=0.25,
            clipboard_clear_delay_sec=0.12,
        ),
        summary_fn=lambda context: summarizer.summarize_context(
            live_context=context[-summary_window_chars:],
            max_words=20,
        ),
    )

    def _on_text(text: str, _ts: float) -> None:
        feeder.enqueue(text)

    wait_seconds = max(int(round(settings.transcript_delay_sec)), 0)
    print("Modo --transcript: usa Ctrl+V para pegar y avanzar el resumen actual.")
    if wait_seconds > 0:
        for remaining in range(wait_seconds, 0, -1):
            print(
                f"\rComenzando en {remaining} segundo(s)...",
                end="",
                flush=True,
            )
            time.sleep(1.0)
        print("\rComenzando transcript ahora...                    ")

    feeder.start()
    capture_source.start(_on_text)

    try:
        while True:
            feeder.pump()
            capture_error = capture_source.pop_error()
            if capture_error is not None:
                print(f"Error en captura de transcript: {capture_error}")
                return 1

            feeder_error = feeder.pop_error()
            if feeder_error is not None:
                print(f"Error en feeder de transcript: {feeder_error}")
                return 1

            time.sleep(0.03)
    except KeyboardInterrupt:
        print("\nDetenido por usuario.")
    finally:
        capture_source.stop()
        feeder.stop()

    return 0


def _run_literal_mode(args, settings) -> int:
    from live_reply_assistant.llm.groq_client import GroqConfig, GroqReplyGenerator
    from live_reply_assistant.core.live_clipboard_feeder import LiveClipboardFeeder
    from live_reply_assistant.core.live_clipboard_feeder import (
        LiveClipboardFeederConfig,
    )

    literal_window_chars = max(settings.context_window_chars * 8, 9000)

    try:
        summarizer = GroqReplyGenerator(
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
        print(f"Error configurando LLM para literally: {exc}")
        print("Completa GROQ_API_KEY en .env")
        return 1

    try:
        capture_source = _create_capture_source(args, settings)
    except Exception as exc:
        print(f"Error configurando captura para literally: {exc}")
        return 1

    feeder = LiveClipboardFeeder(
        LiveClipboardFeederConfig(
            initial_delay_sec=0.0,
            min_overlap_chars=8,
            max_context_chars=literal_window_chars,
            dedupe_window=72,
            min_summary_chars=max(min(settings.min_query_chars, 10), 8),
            summary_cooldown_sec=0.20,
            clipboard_clear_delay_sec=0.12,
        ),
        summary_fn=lambda context: summarizer.transcribe_ocr_context(
            live_context=context[-literal_window_chars:],
            max_words=90,
        ),
    )

    def _on_text(text: str, _ts: float) -> None:
        feeder.enqueue(text)

    wait_seconds = max(int(round(settings.transcript_delay_sec)), 0)
    print("Modo --literally: usa Ctrl+V para pegar y avanzar la transcripcion limpia actual.")
    if wait_seconds > 0:
        for remaining in range(wait_seconds, 0, -1):
            print(
                f"\rComenzando en {remaining} segundo(s)...",
                end="",
                flush=True,
            )
            time.sleep(1.0)
        print("\rComenzando literally ahora...                     ")

    feeder.start()
    capture_source.start(_on_text)

    try:
        while True:
            feeder.pump()
            capture_error = capture_source.pop_error()
            if capture_error is not None:
                print(f"Error en captura de literally: {capture_error}")
                return 1

            feeder_error = feeder.pop_error()
            if feeder_error is not None:
                print(f"Error en feeder de literally: {feeder_error}")
                return 1

            time.sleep(0.03)
    except KeyboardInterrupt:
        print("\nDetenido por usuario.")
    finally:
        capture_source.stop()
        feeder.stop()

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Asistente en tiempo real con OCR de captions + RAG + Groq."
    )
    parser.add_argument(
        "--style",
        default="professional",
        help="Estilo de respuesta sugerida (professional, casual, concise, etc).",
    )
    parser.add_argument(
        "--select",
        action="store_true",
        help="Selecciona visualmente y guarda la region OCR de captions.",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help=(
            "Muestra solo sugerencias y las revela al presionar Enter. "
            "El calculo sigue corriendo en segundo plano."
        ),
    )
    parser.add_argument(
        "--transcript",
        action="store_true",
        help=(
            "Resume el ultimo contexto OCR con LLM, lo deja en el portapapeles "
            "y usa Ctrl+V para pegar y avanzar al siguiente."
        ),
    )
    parser.add_argument(
        "--literally",
        action="store_true",
        help=(
            "Limpia el bloque OCR con LLM como transcripcion fiel, "
            "lo deja en el portapapeles y usa Ctrl+V para pegar y avanzar."
        ),
    )
    parser.add_argument(
        "--capture-source",
        default="screen_ocr",
        choices=("chrome", "screen_ocr"),
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--ocr-region",
        default="",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--ocr-monitor",
        type=int,
        default=None,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--ocr-interval-sec",
        type=float,
        default=None,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--ocr-min-chars",
        type=int,
        default=None,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--ocr-duplicate-ratio",
        type=float,
        default=None,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--ocr-languages",
        default="en,es",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--ocr-gpu",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--ocr-engine",
        default=None,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--ocr-list-monitors",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--ocr-select-region",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--livecursor",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args()

    if args.ocr_select_region:
        args.select = True
    if args.livecursor:
        args.transcript = True
        args.capture_source = "chrome"

    selected_modes = int(bool(args.live)) + int(bool(args.transcript)) + int(bool(args.literally))
    if selected_modes > 1:
        print("No se puede combinar --live, --transcript y --literally entre si.")
        return 1
    if args.ocr_list_monitors:
        return _print_ocr_monitors()

    settings = load_settings()
    if args.livecursor:
        return _run_livecursor_mode(settings, start_delay_sec=5.0)

    clipboard_mode = args.transcript or args.literally
    if args.capture_source == "screen_ocr":
        _resolve_ocr_runtime_args(args, settings, transcript_mode=clipboard_mode)

    if args.select:
        if args.capture_source != "screen_ocr":
            print("--select requiere OCR de pantalla.")
            return 1
        print("Abriendo selector visual de region OCR...")
        try:
            selected_region = _select_ocr_region(max(args.ocr_monitor, 1))
        except Exception as exc:
            print(f"No fue posible abrir el selector OCR: {exc}")
            return 1
        if selected_region is None:
            print("Seleccion OCR cancelada.")
            return 1
        args.ocr_region = _store_selected_ocr_region(args.ocr_monitor, selected_region)
        print(f"Region OCR guardada: {args.ocr_region}")
        if not args.live and not args.transcript and not args.literally:
            print("La proxima ejecucion reutilizara esta region automaticamente.")
            return 0

    if args.transcript:
        return _run_transcript_mode(args, settings)
    if args.literally:
        return _run_literal_mode(args, settings)

    from live_reply_assistant.core.realtime_assistant import RealtimeAssistant
    from live_reply_assistant.llm.groq_client import GroqConfig, GroqReplyGenerator
    from live_reply_assistant.rag.vector_store import LocalRAGIndex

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
        capture_source = _create_capture_source(args, settings)
    except Exception as exc:
        if args.capture_source == "chrome":
            print(f"Error configurando bridge de Chrome: {exc}")
        else:
            print(f"Error configurando OCR de pantalla: {exc}")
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

    _print_capture_banner(args, settings)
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
