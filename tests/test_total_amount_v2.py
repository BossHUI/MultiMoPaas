from unittest import TestCase

from multimopaas.ocr import OCRLine, OCRSnapshot
from multimopaas.receipt import CANDIDATE_RULES, answer_question, extract_fields


def line(text, x, y, width):
    return OCRLine(text, 0.98, ((x, y), (x + width, y), (x + width, y + 30), (x, y + 30)))


def snapshot(*lines):
    return OCRSnapshot(lines, {}, 1.0)


class TotalAmountRuleTests(TestCase):
    def candidate(self, *lines):
        return extract_fields(snapshot(*lines), rules_version=CANDIDATE_RULES)

    def test_split_total_is_joined_by_position_not_input_order(self):
        label = line("TOTAL", 45, 200, 97)
        value = line("AMOUNT:172.40", 147, 200, 240)
        tax_label = line("TOTAL", 45, 145, 97)
        tax_value = line("TAX：17.40", 140, 145, 210)
        self.assertEqual(
            extract_fields(snapshot(tax_label, tax_value, label, value))["total_including_tax"].status, "missing"
        )
        fields = self.candidate(tax_label, tax_value, value, label)
        total = fields["total_including_tax"]
        self.assertEqual((total.status, total.value), ("ok", "172.40"))
        self.assertEqual({item.line for item in total.evidence}, {label, value})
        self.assertIs(answer_question("含税合计是多少？", fields).evidence, total.evidence)

    def test_different_row_or_distant_column_is_not_joined(self):
        for x, y in ((147, 250), (250, 200)):
            with self.subTest(x=x, y=y):
                result = self.candidate(line("TOTAL", 45, 200, 97), line("AMOUNT: 172.40", x, y, 220))
                self.assertEqual(result["total_including_tax"].status, "missing")

    def test_tax_token_cannot_be_skipped_to_take_a_later_amount(self):
        fields = self.candidate(
            line("TOTAL", 45, 200, 97),
            line("TAX", 142, 200, 30),
            line("AMOUNT: 17.40", 173, 200, 220),
        )
        self.assertEqual(fields["total_including_tax"].status, "missing")

    def test_intact_label_and_existing_total_still_conflict(self):
        fields = self.candidate(line("TOTAL AMOUNT: 172.40", 45, 200, 270), line("TOTAL: 174.40", 45, 245, 260))
        self.assertEqual(fields["total_including_tax"].status, "conflict")
        self.assertEqual(len(fields["total_including_tax"].evidence), 2)
