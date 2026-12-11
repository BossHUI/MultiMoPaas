"""Review triage and conservative arithmetic checks over the original OCR."""

import re
from dataclasses import asdict
from decimal import Decimal

from .receipt import Evidence, line_box, parse_total

TOTAL = "total_including_tax"
TOTAL_LABEL = re.compile(r"(?:grand\s+total|total(?:\s+incl\.?\s+tax)?|价税合计|含税合计|含税总额)\s*[:：]?", re.I)
DOT_GROUPED = re.compile(r"(?:Rp\.?\s*)?[1-9][0-9]{0,2}(?:\.[0-9]{3})+", re.I)
COMPONENTS = {
    "subtotal": r"subtotal\s+excl(?:uding)?\.?\s+tax|未税小计|不含税小计",
    "tax": r"tax(?:\s+amount)?|税额",
    "total": r"(?:grand\s+)?total\s+incl(?:uding)?\.?\s+tax|价税合计|含税合计|含税总额",
}
CURRENCIES = r"CNY|USD|IDR|EUR|GBP|JPY|KRW|MYR|SGD|INR|BDT|AUD|CAD|HKD|TWD"
ARITHMETIC_LINE = {
    name: re.compile(rf"(?:{label})\s*[:：]?\s*({CURRENCIES})\s*(-?[0-9]{{1,12}}(?:\.[0-9]{{1,2}})?)", re.I)
    for name, label in COMPONENTS.items()
}
ADJUSTMENT = re.compile(
    r"\b(discount|rebate|coupon|rounding|adjustment|shipping|delivery|freight|gratuity|tip|fee|surcharge"
    r"|service|vat|gst|levy|other\s+tax)\b|折扣|优惠|抵扣|舍入|抹零|运费|服务费|附加税|手续费|包装费|餐盒费|配送费", re.I
)
AMOUNT_LABEL = re.compile(r"^(?:subtotal\b|(?:grand\s+)?total\b|tax\b|小计|未税小计|不含税小计|税额|价税合计|含税合计|含税总额)", re.I)
PRIORITIES = {"amount_conflict": 0, "suspected_wrong_column": 1, "insufficient_evidence": 2,
              "arithmetic_discrepancy": 3, "feedback": 4}


def ocr_ref(index, line):
    return asdict(Evidence(index, line))


def column_candidates(snapshot):
    """Flag separated amounts with competing columns or partial row alignment."""
    anchors, values = [], []
    for index, line in enumerate(snapshot.lines):
        if not line.polygon:
            continue
        text = line.text.strip()
        if TOTAL_LABEL.fullmatch(text):
            anchors.append((index, line_box(line)))
        elif parse_total(text) is not None or DOT_GROUPED.fullmatch(text):
            values.append((index, line_box(line)))
    suspect = set()
    for anchor, (_, top, right, bottom) in anchors:
        height = bottom - top
        if height <= 0:
            continue
        row = []
        for index, (left, value_top, _, value_bottom) in values:
            overlap = min(bottom, value_bottom) - max(top, value_top)
            ratio = overlap / height
            if 0 <= left - right <= 20 * height and ratio >= 0.35:
                row.append((index, ratio))
        if len(row) > 1 or (row and row[0][1] < 0.65):
            suspect.add(anchor)
            suspect.update(index for index, _ in row)
    return sorted(suspect)


def arithmetic_hint(snapshot):
    parts = {}
    for index, line in enumerate(snapshot.lines):
        text = line.text.strip()
        if ADJUSTMENT.search(text):
            return None
        for name, pattern in ARITHMETIC_LINE.items():
            match = pattern.fullmatch(text)
            if match:
                if name in parts:
                    return None
                parts[name] = (match[1].upper(), Decimal(match[2]), ocr_ref(index, line))
                break
        else:
            if AMOUNT_LABEL.match(text):
                return None
    if parts.keys() != COMPONENTS.keys() or len({item[0] for item in parts.values()}) != 1:
        return None
    currency, printed, _ = parts["total"]
    calculated = parts["subtotal"][1] + parts["tax"][1]
    if printed == calculated:
        return None
    return {
        "currency": currency, "tax_basis": "exclusive_subtotal_and_inclusive_total",
        "subtotal": format(parts["subtotal"][1], ".2f"), "tax": format(parts["tax"][1], ".2f"),
        "printed_total": format(printed, ".2f"), "calculated_total": format(calculated, ".2f"),
        "difference": format(printed - calculated, ".2f"),
        "evidence": [parts[name][2] for name in COMPONENTS],
    }


def triage(snapshot, result):
    flags = []
    if result["status"] == "conflict":
        flags.append("amount_conflict")
    if column_candidates(snapshot):
        flags.append("suspected_wrong_column")
    if result["status"] == "missing" or (result["status"] == "ok" and not result["evidence"]):
        flags.append("insufficient_evidence")
    if arithmetic_hint(snapshot):
        flags.append("arithmetic_discrepancy")
    return flags
