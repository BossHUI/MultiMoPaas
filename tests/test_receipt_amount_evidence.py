from pathlib import Path
import sys
from unittest import TestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from receipt_amount_evidence import amount_evidence_matches


def polygon(box):
    left, top, right, bottom = box
    return [[left, top], [right, top], [right, bottom], [left, bottom]]


def citation(index, text, box):
    return {"line_index": index, "line": {"text": text, "polygon": polygon(box)}}


class RoleEvidenceTests(TestCase):
    label_box = [23, 50, 102, 68]
    value_box = [372, 50, 458, 68]
    gold = {
        "bbox": [23, 50, 458, 68],
        "value": "89100.00",
        "words": [
            {"role": "label", "text": "TOTAL", "quad": polygon(label_box)},
            {"role": "value", "text": "89.100", "quad": polygon(value_box)},
        ],
    }

    def test_accepts_whole_line_and_separately_localized_wide_fragments(self):
        whole = citation(8, "TOTAL: 89,100", self.gold["bbox"])
        label = citation(5, "Total：", self.label_box)
        value = citation(6, "Rp89,100", self.value_box)
        self.assertTrue(amount_evidence_matches(self.gold, [whole]))
        self.assertTrue(amount_evidence_matches(self.gold, [value, label]))

    def test_identical_value_on_another_row_or_in_another_column_fails(self):
        label = citation(5, "TOTAL", self.label_box)
        for box in ([252, 50, 338, 68], [372, 80, 458, 98]):
            with self.subTest(box=box):
                self.assertFalse(amount_evidence_matches(self.gold, [label, citation(6, "89,100", box)]))

    def test_extra_and_reused_citations_or_wrong_amount_fail(self):
        label = citation(5, "TOTAL", self.label_box)
        value = citation(6, "89,100", self.value_box)
        tax = citation(7, "TAX 8,100", [23, 28, 458, 48])
        repeated_index = citation(5, "89,100", self.value_box)
        wrong_line = citation(8, "TOTAL 8,100", self.gold["bbox"])
        for citations in ([label, value, tax], [label, repeated_index], [wrong_line]):
            with self.subTest(citations=citations):
                self.assertFalse(amount_evidence_matches(self.gold, citations))
