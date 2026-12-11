"""Create synthetic receipt images and their expected text."""

import json
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1] / "samples" / "ocr"


def main():
    font = ImageFont.truetype(Path(os.environ["WINDIR"]) / "Fonts" / "arial.ttf", 42)
    ROOT.mkdir(parents=True, exist_ok=True)
    variants = [
        "clear", "clear", "clear", "rotated", "rotated",
        "low-resolution", "low-resolution", "missing-total", "missing-total", "missing-date",
    ]
    manifest = []
    for index, variant in enumerate(variants, 1):
        fields = {"ID": f"DEMO-{index:03}", "DATE": "2026-12-10", "TOTAL": "128.50"}
        if variant == "missing-total":
            del fields["TOTAL"]
        if variant == "missing-date":
            del fields["DATE"]
        lines = ["SAMPLE RECEIPT", *(f"{key}: {value}" for key, value in fields.items())]
        image = Image.new("RGB", (720, 360), "white")
        draw = ImageDraw.Draw(image)
        for row, line in enumerate(lines):
            draw.text((45, 28 + 70 * row), line, fill="black", font=font)
        if variant == "rotated":
            image = image.rotate(12 if index == 4 else -8, resample=Image.Resampling.BICUBIC, fillcolor="white")
        if variant == "low-resolution":
            image = image.resize((240, 120) if index == 6 else (180, 90), Image.Resampling.LANCZOS)
        filename = f"receipt-{index:03}.png"
        image.save(ROOT / filename)
        manifest.append({"file": filename, "variant": variant, "expected_fields": fields, "expected_lines": lines})

    metadata = {"source": "Synthetic receipt drawn with Pillow and Windows Arial. All values are fabricated.", "samples": manifest}
    (ROOT / "manifest.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
