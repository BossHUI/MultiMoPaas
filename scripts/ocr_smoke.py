"""Run the PP-OCRv5 mobile detection and recognition models on one image."""

import argparse
import hashlib
import json
import sys
from dataclasses import asdict
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from multimopaas.paddle_backend import PaddleCPU


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--models", type=Path, default=Path(".ocr-models"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--expect", action="append", default=[])
    args = parser.parse_args()

    ocr = PaddleCPU(args.models)
    first_result = ocr.recognize(args.image)
    warm_result = ocr.recognize(args.image)
    width, height = first_result.image_size
    if not first_result.lines or not warm_result.lines:
        raise RuntimeError("OCR returned no text for the smoke-test image")
    first = [asdict(line) for line in first_result.lines]
    warm = [asdict(line) for line in warm_result.lines]
    first_ms, warm_ms = first_result.prediction_ms, warm_result.prediction_ms
    missing_lines = {
        run: sorted(set(args.expect) - {line["text"] for line in lines})
        for run, lines in (("first", first), ("warm", warm))
    }

    output = {
        "input": {
            "path": args.image.as_posix(),
            "sha256": hashlib.sha256(args.image.read_bytes()).hexdigest(),
            "width": width,
            "height": height,
        },
        "runtime": ocr.runtime,
        "ocr_snapshot": first_result.metadata(),
        "model_files_sha256": first_result.model_files_sha256,
        "timing_ms": {
            "initialization": ocr.initialization_ms,
            "first_prediction": first_ms,
            "warm_prediction": warm_ms,
        },
        "first_prediction": first,
        "warm_prediction": warm,
        "expected_lines": args.expect,
        "missing_expected_lines": missing_lines,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{len(warm)} lines on CPU, first {first_ms:.3f} ms, warm {warm_ms:.3f} ms")
    print(f"Result: {args.output}")
    if any(missing_lines.values()):
        raise SystemExit(f"Expected lines missing from OCR output: {missing_lines}")


if __name__ == "__main__":
    main()
