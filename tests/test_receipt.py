from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock

from multimopaas.ocr import OCRLine, OCRSnapshot
from multimopaas.receipt import answer_question, extract_fields
from multimopaas.receipt_demo import analyze_receipt


def snapshot(*texts):
    return OCRSnapshot(
        tuple(OCRLine(text, 0.9, ((1, 2), (8, 2), (8, 5), (1, 5))) for text in texts),
        {},
        1.0,
    )


class ReceiptTests(TestCase):
    def test_tax_and_subtotal_do_not_match_total(self):
        fields = extract_fields(snapshot("SUBTOTAL: 128.50", "TOTAL TAX: 7.50", "TOTAL: 136.00", "TAX: 7.50"))
        result = fields["total_including_tax"]
        self.assertEqual((result.status, result.value), ("ok", "136.00"))
        self.assertEqual([e.line_index for e in result.evidence], [2])

    def test_ambiguous_amounts_alone_are_missing(self):
        fields = extract_fields(snapshot("金额：100.00", "税额：13.00", "不含税合计：100.00", "合计：100.00"))
        self.assertEqual(fields["total_including_tax"].status, "missing")

    def test_currency_and_decimal_are_normalized_with_original_evidence(self):
        text = "价税合计（小写）：￥１，２３４．５"
        result = extract_fields(snapshot(text))["total_including_tax"]
        self.assertEqual(result.value, "1234.50")
        self.assertEqual(result.evidence[0].line.text, text)

    def test_invalid_number_or_trailing_comment_is_not_used(self):
        for text in ("TOTAL: 12,34.50", "TOTAL: 123.456", "TOTAL: 34.50 estimate"):
            with self.subTest(text=text):
                self.assertEqual(extract_fields(snapshot(text))["total_including_tax"].status, "missing")

    def test_dates_normalize_to_iso(self):
        for text in ("2024-2-29", "2024/02/29", "2024.2.29", "2024年2月29日"):
            with self.subTest(text=text):
                self.assertEqual(extract_fields(snapshot(f"开票日期：{text}"))["date"].value, "2024-02-29")

    def test_invalid_and_ambiguous_dates_are_missing(self):
        for value in ("2026-02-29", "10/12/2026", "2026-12/10"):
            with self.subTest(value=value):
                self.assertEqual(extract_fields(snapshot(f"DATE: {value}"))["date"].status, "missing")

    def test_document_number_keeps_leading_zeros(self):
        for value in ("0000123", "000-001"):
            with self.subTest(value=value):
                self.assertEqual(extract_fields(snapshot(f"发票号码：{value}"))["document_id"].value, value)

    def test_conflicting_totals_refuse_to_choose_and_keep_evidence(self):
        fields = extract_fields(snapshot("TOTAL: 136.00", "TOTAL: 138.10"))
        result = fields["total_including_tax"]
        answer = answer_question("含税合计是多少？", fields)
        self.assertEqual((result.status, answer.status, answer.answer), ("conflict", "conflict", None))
        self.assertEqual([e.line_index for e in answer.evidence], [0, 1])

    def test_semantically_equal_totals_are_not_a_conflict(self):
        fields = extract_fields(snapshot("TOTAL: $136", "含税合计: 136.00"))
        self.assertEqual(fields["total_including_tax"].value, "136.00")

    def test_supported_questions_and_missing_evidence(self):
        fields = extract_fields(snapshot("DATE: 2026/12/10", "ID: 0010"))
        self.assertEqual(answer_question("什么时候开票？", fields).answer, "2026-12-10")
        self.assertEqual(answer_question("What is the document ID?", fields).answer, "0010")
        answer = answer_question("What is the grand total?", fields)
        self.assertEqual((answer.status, answer.answer, answer.evidence), ("missing", None, ()))

    def test_unsupported_and_multi_intent_questions_are_refused(self):
        fields = extract_fields(snapshot("TAX: 7.50", "TOTAL: 136.00"))
        for question in ("税额是多少？", "供应商是谁？", "日期和总金额是多少？"):
            with self.subTest(question=question):
                answer = answer_question(question, fields)
                self.assertEqual((answer.status, answer.answer, answer.evidence), ("unsupported", None, ()))

    def test_blank_ocr_yields_missing_fields_and_answer(self):
        fields = extract_fields(snapshot())
        self.assertTrue(all(result.status == "missing" for result in fields.values()))
        self.assertEqual(answer_question("编号是什么？", fields).status, "missing")

    def test_both_scenarios_share_one_backend_call_and_original_evidence(self):
        original = snapshot("TOTAL: 136.00")
        recognize = Mock(return_value=original)
        image = Path("sample.png")
        actual, fields, answer = analyze_receipt(image, "总金额是多少？", recognize)
        recognize.assert_called_once_with(image)
        self.assertIs(actual, original)
        self.assertIs(fields["total_including_tax"].evidence, answer.evidence)
        self.assertIs(answer.evidence[0].line, original.lines[0])
