import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from fastapi.testclient import TestClient

from multimopaas.api import create_app
from multimopaas.ocr import OCRLine, OCRSnapshot
from multimopaas.receipt import CANDIDATE_RULES
from multimopaas.review import arithmetic_hint
from multimopaas.store import Document, Store

ROOT = Path(__file__).resolve().parents[1]


def line(text, left=12, top=10, right=180):
    return OCRLine(text, 0.9, ((left, top), (right, top), (right, top + 16), (left, top + 16)))


def snapshot(*lines):
    return OCRSnapshot(lines, {}, 1.0)


class ReviewTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "reviews.sqlite3"
        self.image = (ROOT / "samples/ocr/receipt-001.png").read_bytes()

    def app(self, rules=None):
        args = {"rules_version": rules} if rules else {}
        return TestClient(create_app(self.db, ROOT / ".ocr-models", **args))

    def fixture(self, *lines):
        document_id = str(uuid4())
        Store(self.db).save_document(Document(document_id, "fixture-ocr", snapshot(*lines)), str(uuid4()), {}, {},
                                     image=("image/png", self.image))
        return document_id

    def test_queue_priorities_and_deduplication(self):
        with self.app() as client:
            missing = self.fixture(line("TAX 6.00"))
            columns = self.fixture(line("TOTAL", right=65), line("18.00", left=110), line("24.00", left=210, right=275))
            conflict = self.fixture(line("TOTAL 18.00"), line("TOTAL 24.00", top=38))
            for document in (missing, columns, conflict, conflict):
                response = client.get(f"/v1/documents/{document}/fields")
                self.assertEqual(response.status_code, 200)
            queue = client.get("/v1/reviews").json()["reviews"]
            self.assertEqual([row["document_id"] for row in queue], [conflict, columns, missing])
            self.assertEqual([row["flags"][0] for row in queue],
                             ["amount_conflict", "suspected_wrong_column", "insufficient_evidence"])
            row = client.get(f"/v1/reviews/{queue[1]['review_id']}").json()
            self.assertEqual(row["candidate_lines"], [0, 1, 2])
            self.assertEqual(row["original_result"]["status"], "missing")
            self.assertEqual(client.get("/v1/reviews?limit=1").json()["next_offset"], 1)

    def test_attach_feedback_confirm_reject_and_restart(self):
        with self.app() as client:
            document = self.fixture(line("TOTAL 18.00"), line("TOTAL 24.00", top=38))
            result = client.get(f"/v1/documents/{document}/fields").json()
            pending = client.get("/v1/reviews").json()["reviews"][0]
            reply = client.post("/v1/feedback", json={"document_id": document, "target_request_id": result["request_id"],
                                                      "field": "total_including_tax", "correction": "18.00"})
            self.assertEqual(reply.status_code, 201)
            self.assertEqual(reply.json()["review_id"], pending["review_id"])
            path = f"/v1/reviews/{pending['review_id']}"
            detail = client.get(path).json()
            self.assertEqual(detail["original_result"]["evidence"], result["fields"]["total_including_tax"]["evidence"])
            self.assertEqual(detail["proposed_correction"], "18.00")
            decision = {"decision": "confirmed", "correction": "24.00", "reason": "Checked the printed total."}
            for invalid in ({"decision": "confirmed", "reason": "Checked"}, {**decision, "reason": " "},
                            {**decision, "decision": "rejected"}):
                self.assertEqual(client.post(path + "/decision", json=invalid).status_code, 422)
            confirmed = client.post(path + "/decision", json=decision)
            self.assertEqual(confirmed.status_code, 200)
            self.assertEqual(confirmed.json()["confirmed_value"], "24.00")
            self.assertEqual(client.post(path + "/decision", json=decision).status_code, 409)
            other = self.fixture(line("TAX 6.00"))
            client.post(f"/v1/documents/{other}/questions", json={"question": "含税合计是多少？"})
            rejected = client.get("/v1/reviews").json()["reviews"][0]
            response = client.post(f"/v1/reviews/{rejected['review_id']}/decision",
                                   json={"decision": "rejected", "reason": "The receipt only prints tax."})
            self.assertEqual(response.status_code, 200)
            self.assertIsNone(response.json()["confirmed_value"])
        with self.app(CANDIDATE_RULES) as client:
            retained = client.get(path).json()
            self.assertEqual(retained["version"], "receipt-rules-v1")
            self.assertEqual(retained["original_result"]["origin"], "recorded")
            self.assertEqual(retained["reason"], decision["reason"])
            self.assertEqual(retained["confirmed_value"], "24.00")
            response = client.get(path + "/image")
            self.assertEqual(response.content, self.image)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(len(client.get("/v1/reviews?status=reviewed").json()["reviews"]), 2)
            self.assertEqual(client.get("/health").json()["ocr_predict_calls"], 0)

    def test_legacy_feedback_migrates_once_with_original_link(self):
        shutil.copyfile(ROOT / "artifacts/phase4/feedback.sqlite3", self.db)
        for _ in range(2):
            with self.app() as client:
                reviews = client.get("/v1/reviews").json()["reviews"]
                self.assertEqual(len(reviews), 1)
                row, = reviews
                self.assertEqual(row["review_id"], row["feedback_id"])
                self.assertEqual(row["version"], "receipt-rules-v1")
                detail = client.get(f"/v1/reviews/{row['review_id']}").json()
                self.assertEqual(detail["target_request_id"], row["target_request_id"])
                self.assertEqual(detail["original_result"]["origin"], "reconstructed")
                self.assertTrue(detail["ocr_lines"])
                self.assertFalse(detail["has_image"])
                image = client.get(f"/v1/reviews/{row['review_id']}/image")
                self.assertEqual(image.json()["error"]["code"], "original_image_unavailable")

    def test_arithmetic_alert_preserves_printed_evidence_and_original_result(self):
        with self.app() as client:
            document = self.fixture(line("未税小计: CNY 100.00"), line("税额: CNY 10.00", top=38),
                                    line("价税合计: CNY 112.00", top=64))
            field = f"/v1/documents/{document}/fields"
            original = client.get(field).json()["fields"]["total_including_tax"]
            row, = client.get("/v1/reviews").json()["reviews"]
            self.assertEqual(row["flags"], ["arithmetic_discrepancy"])
            path = f"/v1/reviews/{row['review_id']}"
            hint = client.get(path).json()["arithmetic_hint"]
            self.assertEqual(hint["evidence"][2]["line"]["text"], "价税合计: CNY 112.00")
            self.assertEqual(hint["calculated_total"], "110.00")
            decision = {"decision": "confirmed", "correction": "112.00", "reason": "Printed value checked."}
            self.assertEqual(client.post(path + "/decision", json=decision).status_code, 200)
            self.assertEqual(client.get(field).json()["fields"]["total_including_tax"], original)
            self.assertEqual(client.get("/v1/reviews").json()["reviews"], [])


class ArithmeticTests(TestCase):
    def test_alert_requires_unique_explicit_scope_and_matching_currency(self):
        subtotal = line("Subtotal excl tax: CNY 100.00")
        tax = line("Tax: CNY 10.00")
        total = line("Total incl tax: CNY 112.00")
        result = arithmetic_hint(snapshot(subtotal, tax, total))
        self.assertEqual((result["currency"], result["calculated_total"], result["printed_total"], result["difference"]),
                         ("CNY", "110.00", "112.00", "2.00"))
        for lines in ((subtotal, tax), (subtotal, line("Tax: USD 10.00"), total),
                      (line("Subtotal: CNY 100.00"), tax, total), (subtotal, line("Tax: 10.00"), total),
                      (subtotal, tax, total, line("Rounding: CNY 2.00")),
                      (subtotal, tax, total, line("Service: CNY 2.00")), (subtotal, tax, tax, total),
                      (subtotal, tax, line("Total incl tax: CNY 110.00"))):
            with self.subTest(lines=lines):
                self.assertIsNone(arithmetic_hint(snapshot(*lines)))
