"""Create provenance and labels for the synthetic stage 3 receipt images."""

import hashlib
import json
import math
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "samples/receipt-eval"
FIELDS = ("date", "document_id", "total_including_tax")


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def field(status, value=None):
    return {"status": status, "value": value}


def question(text, expected, boxes=()):
    return {"question": text, "status": expected["status"], "answer": expected["value"], "evidence": list(boxes)}


def evidence(text, box):
    return {"text": text, "bbox": [round(coordinate, 2) for coordinate in box]}


def render(size, rows, font, background="white"):
    image = Image.new("RGB", size, background)
    draw = ImageDraw.Draw(image)
    boxes = []
    for text, x, y in rows:
        draw.text((x, y), text, font=font, fill="black")
        boxes.append(evidence(text, draw.textbbox((x, y), text, font=font)))
    return image, boxes


def transform(image, boxes, name, amount):
    if name == "original":
        return image, boxes
    width, height = image.size
    if name == "low-resolution":
        return image.resize((width // amount, height // amount), Image.Resampling.LANCZOS), [
            evidence(item["text"], [x / amount for x in item["bbox"]]) for item in boxes
        ]
    radians = math.radians(amount)
    cosine, sine = math.cos(radians), math.sin(radians)
    rotated = []
    for item in boxes:
        left, top, right, bottom = item["bbox"]
        vertices = [(x - width / 2, y - height / 2) for x in (left, right) for y in (top, bottom)]
        xs = [x * cosine + y * sine + width / 2 for x, y in vertices]
        ys = [-x * sine + y * cosine + height / 2 for x, y in vertices]
        rotated.append(evidence(item["text"], [min(xs), min(ys), max(xs), max(ys)]))
    return image.rotate(amount, resample=Image.Resampling.BICUBIC, fillcolor="white"), rotated


def sample(identifier, path, template, group, variant, tags, fields, questions, parent=None, legacy=False):
    with Image.open(path) as image:
        size = list(image.size)
    return {
        "id": identifier,
        "image": path.relative_to(ROOT).as_posix(),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "size": size,
        "source": "synthetic; project-authored layout and fabricated values",
        "template_group": template,
        "original_group": group,
        "parent_id": parent,
        "variant": variant,
        "difficulty": "challenging" if variant != "original" or len(tags) > 1 else "clear",
        "tags": tags,
        "legacy_virtual_original": legacy,
        "fields": fields,
        "questions": questions,
    }


def legacy_samples(font):
    folder = ROOT / "samples/ocr"
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    for index, item in enumerate(manifest["samples"], 1):
        stem = f"receipt-{index:03}"
        path = folder / item["file"]
        fields = {
            name: field("ok", item["expected_fields"][key]) if key in item["expected_fields"] else field("missing")
            for name, key in zip(FIELDS, ("DATE", "ID", "TOTAL"), strict=True)
        }
        rows = [(text, 45, 28 + 70 * row) for row, text in enumerate(item["expected_lines"])]
        original, boxes = render((720, 360), rows, font)
        variant = item["variant"]
        amount = {4: 12, 5: -8, 6: 3, 7: 4}.get(index)
        transform_name = variant if amount is not None else "original"
        rendered, boxes = transform(original, boxes, transform_name, amount)
        with Image.open(path) as saved:
            if rendered.tobytes() != saved.convert("RGB").tobytes():
                raise ValueError(f"Legacy image rendering differs from {path}; review the evidence boxes")
        total_refs = [box for box in boxes if box["text"].startswith("TOTAL:")]
        date_refs = [box for box in boxes if box["text"].startswith("DATE:")]
        yield sample(
            stem, path, "stage0-arial-receipts", stem, transform_name, [variant], fields,
            [question("含税合计是多少？", fields["total_including_tax"], total_refs),
             question("开票日期是什么？", fields["date"], date_refs)],
            legacy=amount is not None,
        )


def new_samples(split, fonts):
    # Ground truth comes from the rendered source, independently of the receipt rules.
    records = (
        ("dev-register-a", "register", "2026-11-02", "000037", "172.40", "ok", "TOTAL AMOUNT: 172.40", None),
        ("dev-register-b", "register", "2026-11-03", "000041", None, "conflict", "TOTAL: 204.90", "TOTAL: 214.90"),
        ("dev-register-c", "register", "2026-11-04", "000052", "228.00", "ok", "GRAND TOTAL: 228.00", None),
    ) if split == "dev" else (
        ("frozen-invoice-a", "invoice", "2026-10-12", "009014", "327.15", "ok", "TOTAL AMOUNT: 327.15", None),
        ("frozen-invoice-b", "invoice", "2026-10-13", "009017", None, "conflict", "TOTAL: 102.00", "TOTAL: 111.00"),
        ("frozen-invoice-c", "invoice", "2026-10-14", "009020", "468.70", "ok", "TOTAL INCL. TAX: 468.70", None),
        ("frozen-statement-a", "statement", "2026-09-21", "000601", None, "missing", None, None),
        ("frozen-statement-b", "statement", "2026-09-22", "000604", "749.03", "ok", "GRAND TOTAL: 749.03", None),
        ("frozen-statement-c", "statement", "2026-09-23", "000609", "23.01", "ok", "TOTAL: 23.01", None),
    )
    for identifier, template, date, number, total, status, line, second in records:
        fields = dict(zip(FIELDS, (field("ok", date), field("ok", number), field(status, total)), strict=True))
        if template == "register":
            size = (720, 390)
            rows = [("COUNTER REGISTER", 35, 22), (f"ID: {number}", 40, 92),
                    (f"DATE: {date.replace('-', '/')}", 40, 143), ("TOTAL TAX: 17.40", 40, 198)]
            total_positions = [(40, 255), (40, 309)]
        elif template == "invoice":
            size = (820, 460)
            rows = [("SERVICE INVOICE", 265, 24), (f"INVOICE NO: {number}", 290, 116),
                    (f"INVOICE DATE: {date.replace('-', '.')}", 54, 180), ("TAX: 27.15", 83, 251)]
            total_positions = [(255, 315), (255, 370)]
        else:
            size = (640, 520)
            rows = [("PAYMENT STATEMENT", 33, 46), ("PERIOD CLOSED", 226, 130),
                    (f"RECEIPT NO: {number}", 67, 222), (f"RECEIPT DATE: {date}", 67, 280),
                    ("TAX: 8.90", 301, 366)]
            total_positions = [(63, 431)]
        totals = [text for text in (line, second) if text is not None]
        rows.extend((text, x, y) for text, (x, y) in zip(totals, total_positions))
        original, box_list = render(size, rows, fonts[template])
        derivatives = {
            "dev-register-c": ("rotated", 10),
            "frozen-invoice-c": ("low-resolution", 2),
            "frozen-statement-b": ("rotated", -11),
        }
        variants = [("original", None)] + ([derivatives[identifier]] if identifier in derivatives else [])
        for variant, amount in variants:
            img, boxes = transform(original, box_list, variant, amount)
            new_id = identifier if variant == "original" else f"{identifier}-{variant}"
            path = DATA / "images" / f"{new_id}.png"
            img.save(path)
            date_text = next(item for item in boxes if "DATE:" in item["text"])
            refs = [item for item in boxes if item["text"] in totals]
            qs = [question("含税合计是多少？", fields["total_including_tax"], refs),
                  question("开票日期是什么？", fields["date"], [date_text]),
                  question("供应商是谁？", field("unsupported"))]
            tags = ["tax-present"]
            if status != "ok":
                tags.append("amount-conflict" if status == "conflict" else "missing-total")
            if line and line.startswith("TOTAL AMOUNT:"):
                tags.append("total-amount-label")
            if variant != "original":
                tags.append(variant)
            yield sample(new_id, path, template, identifier, variant, tags, fields, qs,
                         parent=identifier if variant != "original" else None)


def main():
    (DATA / "images").mkdir(parents=True, exist_ok=True)
    windows_fonts = Path(os.environ["WINDIR"]) / "Fonts"
    fonts = {
        "legacy": ImageFont.truetype(windows_fonts / "arial.ttf", 42),
        "register": ImageFont.truetype(windows_fonts / "consola.ttf", 35),
        "invoice": ImageFont.truetype(windows_fonts / "times.ttf", 36),
        "statement": ImageFont.truetype(windows_fonts / "calibrib.ttf", 36),
    }
    for split in ("dev", "frozen"):
        rows = list(legacy_samples(fonts["legacy"])) if split == "dev" else []
        rows.extend(new_samples(split, fonts))
        write_json(DATA / f"{split}.json", {
            "schema_version": 1, "dataset_version": "receipt-synthetic-v1", "split": split, "samples": rows,
        })


if __name__ == "__main__":
    main()
