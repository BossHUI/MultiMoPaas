"""Extract receipt fields and answer supported questions from OCR evidence."""

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from unicodedata import normalize

from .ocr import OCRLine, OCRSnapshot

BASELINE_RULES = "receipt-rules-v1"
CANDIDATE_RULES = "receipt-rules-v2"
IDR_TOTAL_RULES = "receipt-rules-v3"
RULES_VERSIONS = (BASELINE_RULES, CANDIDATE_RULES, IDR_TOTAL_RULES)


@dataclass(frozen=True)
class Evidence:
    line_index: int
    line: OCRLine


@dataclass(frozen=True)
class FieldResult:
    status: str
    value: str | None = None
    evidence: tuple[Evidence, ...] = ()


@dataclass(frozen=True)
class Answer:
    status: str
    field: str | None = None
    answer: str | None = None
    evidence: tuple[Evidence, ...] = ()


def parse_date(value: str) -> str | None:
    value = re.sub(r"([0-9]+)年([0-9]+)月([0-9]+)日", r"\1-\2-\3", value)
    match = re.fullmatch(r"([0-9]{4})([-/.])([0-9]{1,2})\2([0-9]{1,2})", value)
    if not match:
        return None
    try:
        return date(*map(int, match.group(1, 3, 4))).isoformat()
    except ValueError:
        return None


def parse_id(value: str) -> str | None:
    if re.fullmatch(r"[A-Za-z0-9]+(?:[-/][A-Za-z0-9]+)*", value):
        return value
    return None


def parse_total(value: str) -> str | None:
    match = re.fullmatch(
        r"(?:(?:USD|CNY|RMB|[¥$])\s*)?(-?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]{1,2})?)(?:\s*元)?",
        value,
        re.IGNORECASE,
    )
    if match:
        amount = Decimal(match[1].replace(",", ""))
        return format(abs(amount) if amount.is_zero() else amount, ".2f")
    return None


FIELD_RULES = {
    "date": (r"date|invoice date|receipt date|日期|开票日期", parse_date),
    "document_id": (r"id|invoice (?:no\.?|number)|receipt (?:no\.?|number)|单据编号|单据号码|发票号码|编号", parse_id),
    "total_including_tax": (
        r"total|grand total|total incl\.? tax|含税合计|含税总额|价税合计(?:\s*\(小写\))?",
        parse_total,
    ),
}

QUESTION_PATTERNS = {
    "date": r"(?:开票日期|单据日期|日期)(?:是(?:什么|多少|哪天)|是什么时候)?|什么时候开票|(?:what is the )?(?:invoice |receipt )?date",
    "document_id": r"(?:单据编号|发票号码|单据号码|编号)(?:是(?:什么|多少))?|(?:what is the )?(?:invoice number|receipt number|document id|id)",
    "total_including_tax": r"(?:含税合计|含税总额|价税合计|总金额)(?:是)?(?:多少(?:钱)?|是什么)?|(?:what is the )?(?:grand total|total(?: including tax)?)",
}


def line_box(line: OCRLine):
    xs, ys = zip(*line.polygon)
    return min(xs), min(ys), max(xs), max(ys)


def total_amount_candidates(lines):
    """Recognize TOTAL AMOUNT as one label, including adjacent OCR fragments."""
    for label_index, label, text in lines:
        whole = re.fullmatch(r"TOTAL\s+AMOUNT(?:\s*[:=]\s*|\s+)(.+)", text, re.IGNORECASE)
        if whole:
            if (value := parse_total(whole[1].strip())) is not None:
                yield value, (Evidence(label_index, label),)
            continue
        if text.casefold() != "total" or not label.polygon:
            continue

        left, top, right, bottom = line_box(label)
        height = bottom - top
        if not height:
            continue
        neighbors = []
        for index, line, fragment in lines:
            if not fragment or not line.polygon:
                continue
            x, y, x_end, y_end = line_box(line)
            overlap = min(bottom, y_end) - max(top, y)
            # The next fragment must share the text row and begin beside the label.
            if (x > left and x_end > right and -height / 2 <= x - right <= height
                    and overlap >= 0.60 * max(height, y_end - y)):
                neighbors.append((x, index, line, fragment))
        if neighbors:
            _, index, line, fragment = min(neighbors, key=lambda item: item[:2])
            match = re.fullmatch(r"AMOUNT(?:\s*[:=]\s*|\s+)(.+)", fragment, re.IGNORECASE)
            if match and (value := parse_total(match[1].strip())) is not None:
                yield value, (Evidence(label_index, label), Evidence(index, line))


def split_idr_totals(lines, *, allow_comma_groups=False, max_gap_heights=12):
    """Match a split, dot-grouped total near an Indonesian tax label."""
    tax_label = re.compile(r"^(?:[0-9]{1,2}%\s*)?(?:PB[\s-]*1(?=\b|[0-9]{1,2}%)|PAJAK\b)", re.IGNORECASE)
    separator = r"[.,]" if allow_comma_groups else r"\."
    grouped = re.compile(rf"(?:Rp\.?\s*)?([1-9][0-9]{{0,2}}({separator})[0-9]{{3}}(?:\2[0-9]{{3}})*)", re.IGNORECASE)
    tax_boxes, amounts = [], []
    for index, line, text in lines:
        if not line.polygon:
            continue
        if tax_label.match(text):
            tax_boxes.append(line_box(line))
        if compound := grouped.fullmatch(text):
            amounts.append((index, line, line_box(line), compound[1].replace(compound[2], "") + ".00"))
    for index, label, text in lines:
        if not label.polygon or not re.fullmatch(r"(?:GRAND\s+)?TOTAL\s*:?", text, re.IGNORECASE):
            continue
        left, top, right, bottom = line_box(label)
        height = bottom - top
        if not height or not any(abs(x - left) <= 2 * height and 0 < top + bottom - y - end <= 12 * height
                                 for x, y, _, end in tax_boxes):
            continue
        neighbors = [(amount_index, amount, value) for amount_index, amount, (x, y, _, end), value in amounts
                     if 0 <= x - right <= max_gap_heights * height
                     and min(bottom, end) - max(top, y) >= 0.65 * max(height, end - y)]
        if len(neighbors) == 1:
            amount_index, amount, value = neighbors[0]
            yield value, (Evidence(index, label), Evidence(amount_index, amount))


def extract_fields(snapshot: OCRSnapshot, *, rules_version: str = BASELINE_RULES,
                   idr_candidates=split_idr_totals) -> dict[str, FieldResult]:
    results = {}
    lines = [(index, line, normalize("NFKC", line.text).strip()) for index, line in enumerate(snapshot.lines)]
    for field, (labels, parse) in FIELD_RULES.items():
        pattern = re.compile(rf"^(?:{labels})(?:\s*[:=]\s*|\s+)(.+)$", re.IGNORECASE)
        candidates = []
        for index, line, text in lines:
            match = pattern.fullmatch(text)
            if match and (value := parse(match[1].strip())) is not None:
                candidates.append((value, (Evidence(index, line),)))
        if field == "total_including_tax" and rules_version == CANDIDATE_RULES:
            candidates.extend(total_amount_candidates(lines))
        if field == "total_including_tax" and rules_version == IDR_TOTAL_RULES and not candidates:
            candidates.extend(idr_candidates(lines))
        if not candidates:
            results[field] = FieldResult("missing")
            continue
        values = {value for value, _ in candidates}
        evidence_by_index = {item.line_index: item for _, refs in candidates for item in refs}
        evidence = tuple(evidence_by_index[index] for index in sorted(evidence_by_index))
        if len(values) == 1:
            results[field] = FieldResult("ok", candidates[0][0], evidence)
        else:
            results[field] = FieldResult("conflict", evidence=evidence)
    return results


def answer_question(question: str, fields: dict[str, FieldResult]) -> Answer:
    text = " ".join(normalize("NFKC", question).casefold().strip().rstrip("?。.！!").split())
    for field, pattern in QUESTION_PATTERNS.items():
        if re.fullmatch(pattern, text):
            result = fields[field]
            return Answer(result.status, field, result.value, result.evidence)
    return Answer("unsupported")
