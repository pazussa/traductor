from __future__ import annotations

import argparse
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from live_reply_assistant.capture.screen_region_selector import select_screen_region


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Selector visual de region OCR para captions."
    )
    parser.add_argument(
        "--monitor",
        type=int,
        default=1,
        help="Indice de monitor para la seleccion (1 = principal).",
    )
    args = parser.parse_args()

    try:
        selection = select_screen_region(args.monitor)
    except Exception as exc:
        print(f"No fue posible abrir el selector OCR: {exc}")
        return 1

    if selection is None:
        print("Seleccion cancelada.")
        return 1

    csv_region = selection.as_csv()
    print(f"REGION={csv_region}")
    print(
        "COMANDO="
        "python scripts/run_realtime.py --style professional "
        f"--capture-source screen_ocr --ocr-monitor {selection.monitor_index} "
        f"--ocr-region {csv_region}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
