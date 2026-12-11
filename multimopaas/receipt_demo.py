"""Read a receipt once and print its fields and one grounded answer as JSON."""

import argparse
import hashlib
import json
import sys
from collections.abc import Callable
from contextlib import redirect_stdout
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from .image_frame import display_frame
from .ocr import OCRSnapshot
from .paddle_backend import PaddleCPU
from .receipt import Answer, FieldResult, answer_question, extract_fields


def analyze_receipt(
    image: Path, question: str, recognize: Callable[[Path], OCRSnapshot]
) -> tuple[OCRSnapshot, dict[str, FieldResult], Answer]:
    snapshot = recognize(image)
    fields = extract_fields(snapshot)
    return snapshot, fields, answer_question(question, fields)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--question", required=True)
    parser.add_argument("--models", type=Path, default=Path(".ocr-models"))
    args = parser.parse_args()
    request_id = str(uuid4())

    from PIL import Image

    try:
        with Image.open(args.image) as image:
            if image.format not in {"PNG", "JPEG", "BMP", "WEBP"} or getattr(image, "n_frames", 1) != 1:
                raise ValueError("Expected a single-frame PNG, JPEG, BMP or WebP image")
            image.load()
            (width, height), orientation = display_frame(image)
        sha256 = hashlib.sha256(args.image.read_bytes()).hexdigest()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as error:
        parser.exit(2, f"request_id={request_id} error=invalid_image: {error}\n")

    try:
        with redirect_stdout(sys.stderr):
            backend = PaddleCPU(args.models)
            snapshot, fields, answer = analyze_receipt(args.image, args.question, backend.recognize)
    except Exception as error:
        parser.exit(1, f"request_id={request_id} backend=paddle_cpu error=ocr_failed: {error}\n")

    output = {
        "request_id": request_id,
        "input": {"filename": args.image.name, "sha256": sha256, "width": width, "height": height,
                  "exif_orientation": orientation},
        "backend": "paddle_cpu",
        "runtime": backend.runtime,
        "ocr_predict_calls": backend.predict_calls,
        "initialization_ms": backend.initialization_ms,
        "ocr": asdict(snapshot),
        "fields": {name: asdict(result) for name, result in fields.items()},
        "qa": {"question": args.question, **asdict(answer)},
    }
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
