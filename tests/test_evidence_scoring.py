from unittest import TestCase

from scripts.receipt_eval_data import EVIDENCE_V1, EVIDENCE_V2, evidence_matches


def reference(text, box):
    return {"text": text, "bbox": box}


def citation(index, text, box):
    left, top, right, bottom = box
    return {"line_index": index, "line": {
        "text": text, "polygon": [[left, top], [right, top], [right, bottom], [left, bottom]],
    }}


class FragmentEvidenceTests(TestCase):
    def setUp(self):
        self.expected = [reference("TOTAL AMOUNT: 172.40", (40, 259, 420, 281))]
        self.label = citation(5, "TOTAL", (39, 256, 141, 291))
        self.value = citation(6, "AMOUNT：172.40", (146, 257, 420, 291))

    def test_recombined_original_fragments_leave_legacy_score_unchanged(self):
        self.assertFalse(evidence_matches(self.expected, [self.label, self.value], EVIDENCE_V1))
        self.assertTrue(evidence_matches(self.expected, [self.value, self.label], EVIDENCE_V2))

    def test_same_line_can_supply_three_fragments_with_numeric_token_split(self):
        label = citation(0, "TOTAL AMOUNT:", (40, 259, 240, 281))
        digits = citation(1, "172.", (246, 259, 340, 281))
        decimals = citation(2, "40", (342, 259, 418, 281))
        self.assertTrue(evidence_matches(self.expected, [decimals, digits, label], EVIDENCE_V2))

    def test_full_line_remains_valid(self):
        actual = [citation(0, "Total Amount：172.40", (38, 260, 432, 284))]
        self.assertTrue(evidence_matches(self.expected, actual, EVIDENCE_V1))
        self.assertTrue(evidence_matches(self.expected, actual, EVIDENCE_V2))

    def test_split_evidence_requires_every_fragment(self):
        for incomplete in ([self.label], [self.value]):
            self.assertFalse(evidence_matches(self.expected, incomplete, EVIDENCE_V1))
            self.assertFalse(evidence_matches(self.expected, incomplete, EVIDENCE_V2))

    def test_tax_substitution_and_extra_tax_citation_fail(self):
        tax = citation(7, "TAX:172.40", (148, 257, 420, 290))
        wrong_number = citation(6, "AMOUNT:17.40", (146, 257, 420, 291))
        for actual in ([self.label, tax], [self.label, wrong_number], [self.label, self.value, tax]):
            with self.subTest(actual=actual):
                self.assertFalse(evidence_matches(self.expected, actual, EVIDENCE_V2))

    def test_cross_row_and_cross_column_fail_even_if_text_combines(self):
        candidates = [
            (self.expected, citation(6, "AMOUNT:172.40", (146, 307, 420, 342))),
            ([reference("TOTAL AMOUNT: 172.40", (40, 259, 598, 281))],
             citation(6, "AMOUNT:172.40", (291, 257, 598, 291))),
        ]
        for expected, misplaced in candidates:
            self.assertFalse(evidence_matches(expected, [self.label, misplaced], EVIDENCE_V2))

    def test_large_fragment_and_reused_line_id_fail(self):
        large = citation(6, "AMOUNT:172.40", (146, 0, 520, 440))
        reused = citation(5, "AMOUNT:172.40", (146, 257, 420, 291))
        for bad in (large, reused):
            self.assertFalse(evidence_matches(self.expected, [self.label, bad], EVIDENCE_V2))

    def test_conflict_requires_separate_evidence_for_each_reference(self):
        other = reference("TOTAL: 180.00", (50, 355, 390, 385))
        actual = citation(7, "TOTAL:180.00", (48, 350, 395, 393))
        self.assertTrue(evidence_matches([other, *self.expected], [self.label, actual, self.value], EVIDENCE_V2))
        self.assertFalse(evidence_matches([*self.expected, *self.expected],
                                          [self.label, self.value], EVIDENCE_V2))

    def test_missing_or_degenerate_citation_does_not_support_answer(self):
        self.assertTrue(evidence_matches([], [], EVIDENCE_V2))
        self.assertFalse(evidence_matches([], [self.label], EVIDENCE_V2))
        self.assertFalse(evidence_matches(self.expected, [], EVIDENCE_V2))
        self.assertFalse(evidence_matches(self.expected, [self.label, citation(7, "AMOUNT:172.40", (150, 280, 150, 281))],
                                          EVIDENCE_V2))
