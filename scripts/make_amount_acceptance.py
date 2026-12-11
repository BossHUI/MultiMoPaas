"""Render held-out amount-confusion receipts and their gold evidence."""

import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from make_receipt_eval_samples import DATA, FIELDS, evidence, field, question, sample, transform, write_json

ASK_TOTAL = "含税合计是多少？"
ASK_DATE = "开票日期是什么？"


def render_case(template, style, date, number, amounts):
    size, background, heading, title_at, date_at, id_at, rule_y, body_font, title_font = style
    image = Image.new("RGB", size, background)
    draw = ImageDraw.Draw(image)
    if template == "gate-terminal":
        draw.rectangle((0, 0, 37, size[1]), fill="#e1e9ed")
    elif template == "gate-ledger":
        draw.rectangle((24, 22, size[0] - 24, size[1] - 22), outline="#ced2c0", width=2)
    elif template == "gate-slip":
        draw.rounded_rectangle((22, 28, size[0] - 22, 120), radius=12, fill="#e5eef2")
    else:
        draw.line((size[0] - 48, 15, size[0] - 48, size[1] - 15), fill="#dccfca", width=5)
    draw.line((54, rule_y, size[0] - 65, rule_y), fill="#a2a6a3", width=2)
    draw.text(title_at, heading, font=title_font, fill="#1f2631")

    def draw_text(position, text):
        draw.text(position, text, font=body_font, fill="#141719")
        return draw.textbbox(position, text, font=body_font)

    date_text = f"DATE: {date}"
    annotations = [evidence(date_text, draw_text(date_at, date_text))]
    draw_text(id_at, f"ID: {number}")
    for cited, x, y, parts in amounts:
        boxes = []
        for part in parts:
            box = draw_text((x, y), part)
            boxes.append(box)
            # A printed gap makes OCR fragmentation plausible at this boundary.
            x = box[2] + 19
        if cited:
            annotations.append(evidence(" ".join(parts), (
                boxes[0][0], min(box[1] for box in boxes), boxes[-1][2], max(box[3] for box in boxes),
            )))
    return image, annotations


def main():
    fonts = Path(os.environ["WINDIR"]) / "Fonts"
    def font(name, size):
        return ImageFont.truetype(fonts / name, size)

    styles = {
        "gate-terminal": ((720, 428), "#f6f8f8", "TRANSIT KIOSK", (62, 33), (58, 106), (394, 107),
                          176, font("segoeui.ttf", 32), font("segoeuib.ttf", 42)),
        "gate-ledger": ((846, 462), "#fcfbf4", "MARKET PAYMENT LEDGER", (119, 49), (56, 152), (527, 150),
                        115, font("cour.ttf", 30), font("courbd.ttf", 37)),
        "gate-slip": ((650, 503), "#fff", "DEPOT CASH SLIP", (45, 47), (76, 151), (76, 201),
                      261, font("verdana.ttf", 28), font("verdanab.ttf", 36)),
        "gate-counter": ((782, 482), "#fffaf7", "WORKSHOP CASH DESK", (85, 59), (70, 161), (475, 223),
                         124, font("tahoma.ttf", 31), font("tahomabd.ttf", 38)),
    }
    # Labels and gold values are declared here before any OCR run.
    cases = [
        ("amt-terminal-split", "gate-terminal", field("ok", "182.40"), ("split-label", "nearby-tax"), [
            (False, 62, 224, ("TOTAL TAX: 18.24",)), (True, 62, 281, ("TOTAL", "AMOUNT: 182.40")),
        ]),
        ("amt-ledger-split", "gate-ledger", field("ok", "276.05"), ("split-label", "nearby-tax"), [
            (False, 65, 235, ("SUBTOTAL: 250.00",)), (False, 477, 235, ("TAX: 26.05",)),
            (True, 340, 324, ("TOTAL", "AMOUNT: 276.05")),
        ]),
        ("amt-slip-split", "gate-slip", field("ok", "94.07"), ("split-label", "nearby-tax"), [
            (True, 104, 322, ("TOTAL", "AMOUNT: 94.07")), (False, 107, 381, ("TOTAL TAX: 9.40",)),
        ]),
        ("amt-terminal-same-value", "gate-terminal", field("ok", "71.20"), ("same-value-subtotal",), [
            (False, 70, 226, ("SUBTOTAL: 71.20",)), (False, 453, 226, ("TAX: 0.00",)),
            (True, 70, 321, ("TOTAL: 71.20",)),
        ]),
        ("amt-ledger-tax-only", "gate-ledger", field("missing"), ("tax-only",), [
            (False, 64, 242, ("SUBTOTAL: 111.00",)), (False, 460, 301, ("TOTAL TAX: 11.10",)),
        ]),
        ("amt-ledger-cross-column", "gate-ledger", field("missing"), ("cross-column",), [
            (False, 66, 237, ("TAX SUMMARY",)), (False, 515, 237, ("CREDIT NOTE",)),
            (False, 68, 294, ("TOTAL",)), (False, 510, 294, ("AMOUNT: 27.90",)),
        ]),
        ("amt-counter-cross-row", "gate-counter", field("missing"), ("cross-row",), [
            (False, 62, 268, ("TOTAL",)), (False, 198, 351, ("AMOUNT: 39.15",)),
            (False, 430, 404, ("TAX: 3.91",)),
        ]),
        ("amt-counter-conflict", "gate-counter", field("conflict"), ("conflicting-totals",), [
            (True, 72, 225, ("TOTAL: 83.30",)), (False, 73, 280, ("TAX: 8.30",)),
            (True, 72, 351, ("TOTAL: 89.30",)),
        ]),
        ("amt-slip-whole", "gate-slip", field("ok", "303.61"), ("whole-label", "nearby-tax"), [
            (False, 130, 306, ("TOTAL TAX: 30.36",)), (True, 128, 395, ("TOTAL AMOUNT: 303.61",)),
        ]),
    ]
    folder = DATA / "amount-images"
    folder.mkdir(parents=True, exist_ok=True)
    rows = []
    for index, (identifier, template, total, tags, amounts) in enumerate(cases, 1):
        date, number = f"2026-12-{index:02}", f"00{630 + index}"
        image, boxes = render_case(template, styles[template], date, number, amounts)
        fields = dict(zip(FIELDS, (field("ok", date), field("ok", number), total), strict=True))
        variants = [("original", None)]
        if identifier == "amt-terminal-split":
            variants.append(("low-resolution", 2))
        for variant, scale in variants:
            pixels, refs = transform(image, boxes, variant, scale)
            sample_id = identifier if variant == "original" else f"{identifier}-{variant}"
            path = folder / f"{sample_id}.png"
            pixels.save(path)
            rows.append(sample(sample_id, path, template, identifier, variant,
                               list(tags) + ([variant] if variant != "original" else []),
                               fields, [question(ASK_TOTAL, total, refs[1:]), question(ASK_DATE, fields["date"], refs[:1])],
                               parent=identifier if variant != "original" else None))
    write_json(DATA / "amount.json", {
        "schema_version": 1, "dataset_version": "receipt-amount-holdout-v1", "split": "amount", "samples": rows,
    })


if __name__ == "__main__":
    main()
