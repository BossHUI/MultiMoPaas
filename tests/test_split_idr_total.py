from functools import partial
from unittest import TestCase

from multimopaas.ocr import OCRLine, OCRSnapshot
from multimopaas.receipt import BASELINE_RULES, IDR_TOTAL_RULES, extract_fields, split_idr_totals


def line(text, left, top, right, bottom):
    return OCRLine(text, 1.0, ((left, top), (right, top), (right, bottom), (left, bottom)))


class SplitIDRTotalTests(TestCase):
    tax = line("PB-1 10%", 10, 50, 85, 70)
    total = line("TOTAL", 10, 78, 75, 98)
    value = line("31.000", 150, 78, 205, 98)

    def extract(self, *lines, rules=IDR_TOTAL_RULES):
        return extract_fields(OCRSnapshot(lines, {}, 0), rules_version=rules)["total_including_tax"]

    def test_selects_the_total_row_over_same_value_cash(self):
        cash = line("31.000", 150, 101, 205, 121)
        found = self.extract(self.tax, self.total, self.value, cash)
        self.assertEqual((found.status, found.value), ("ok", "31000.00"))
        self.assertEqual([item.line_index for item in found.evidence], [1, 2])
        self.assertEqual(self.extract(self.tax, self.total, self.value, rules=BASELINE_RULES).status, "missing")

    def test_requires_local_tax_context_and_an_unambiguous_same_row_value(self):
        wrong_row = line("31.000", 150, 105, 205, 125)
        competing_value = line("30.000", 208, 78, 260, 98)
        for lines in ((self.total, self.value), (self.tax, self.total, wrong_row),
                      (self.tax, self.total, self.value, competing_value)):
            with self.subTest(lines=lines):
                self.assertEqual(self.extract(*lines).status, "missing")

    def test_keeps_an_existing_complete_total(self):
        complete = line("TOTAL 42.50", 10, 105, 130, 125)
        found = self.extract(self.tax, self.total, self.value, complete)
        self.assertEqual((found.status, found.value), ("ok", "42.50"))

    def test_comma_ablation_leaves_default_and_mixed_separator_behavior_intact(self):
        comma = line("31,000", 150, 78, 215, 98)
        mixed = line("1.234,567", 150, 78, 250, 98)
        candidate = partial(split_idr_totals, allow_comma_groups=True)
        self.assertEqual(self.extract(self.tax, self.total, comma).status, "missing")
        for amount, value in ((comma, "31000.00"), (mixed, None)):
            trial = extract_fields(OCRSnapshot((self.tax, self.total, amount), {}, 0), rules_version=IDR_TOTAL_RULES,
                                   idr_candidates=candidate)
            self.assertEqual(trial["total_including_tax"].value, value)

    def test_gap_ablation_changes_only_maximum_horizontal_distance(self):
        distant = line("31,000", 340, 78, 400, 98)
        snapshot = OCRSnapshot((self.tax, self.total, distant), {}, 0)
        for gap, want in ((12, "missing"), (20, "ok")):
            candidate = partial(split_idr_totals, allow_comma_groups=True, max_gap_heights=gap)
            result = extract_fields(snapshot, rules_version=IDR_TOTAL_RULES, idr_candidates=candidate)
            self.assertEqual(result["total_including_tax"].status, want)
