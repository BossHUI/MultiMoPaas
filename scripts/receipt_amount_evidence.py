"""Score a printed total's label and value against their annotated source regions."""

import re
from unicodedata import normalize

from prepare_cord_receipts import evidence_box, parse_idr
from receipt_eval_data import bbox_iou

SCORER_ID = "receipt-amount-evidence-roles-v1"
TOTAL_LINE = re.compile(r"(.+?)(?:\s*:\s*|\s+)((?:Rp\.?\s*)?[0-9][0-9.,]*(?:,-)?)", re.I)


def normalized_label(text):
    return "".join(normalize("NFKC", text).casefold().strip().rstrip(":").split())


def evidence_rect(reference):
    xs, ys = zip(*reference["line"]["polygon"])
    return min(xs), min(ys), max(xs), max(ys)


def amount_evidence_matches(gold, citations):
    """Accept a whole line or the separately localized label and number."""
    label_words = [word for word in gold["words"] if word["role"] == "label"]
    value_words = [word for word in gold["words"] if word["role"] == "value"]
    if not label_words or not value_words or len(citations) not in (1, 2):
        return False
    if any(not item["line"]["polygon"] for item in citations):
        return False
    label = normalized_label(" ".join(word["text"] for word in label_words))
    if len(citations) == 1:
        citation = citations[0]
        match = TOTAL_LINE.fullmatch(normalize("NFKC", citation["line"]["text"]).strip())
        return bool(match and normalized_label(match[1]) == label and parse_idr(match[2]) == gold["value"]
                    and bbox_iou(evidence_rect(citation), gold["bbox"]) >= 0.30)

    if len({item["line_index"] for item in citations}) != 2:
        return False
    label_box, amount_box = evidence_box(label_words), evidence_box(value_words)
    for left, right in (citations, citations[::-1]):
        label_text = normalized_label(left["line"]["text"])
        amount = parse_idr(normalize("NFKC", right["line"]["text"]))
        if label_text == label and amount == gold["value"] and (
            bbox_iou(evidence_rect(left), label_box) >= 0.30 and bbox_iou(evidence_rect(right), amount_box) >= 0.30
        ):
            return True
    return False
