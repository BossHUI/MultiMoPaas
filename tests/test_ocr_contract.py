from dataclasses import asdict
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient
from numpy import array, zeros
from PIL import Image

from multimopaas.api import create_app
from multimopaas.image_frame import paddle_input
from multimopaas.ocr import OCRContractError, OCRSnapshot
from multimopaas.paddle_backend import snapshot_from_result
from multimopaas.store import Store

ROOT = Path(__file__).resolve().parents[1]
SIZE = (12, 8)
LOWER_RIGHT = ((7, 4), (12, 4), (12, 8), (7, 8))
UPPER_LEFT = ((0, 0), (4, 0), (4, 3), (0, 3))


def paddle_result(texts, scores, polygons):
    return {"doc_preprocessor_res": {"output_img": zeros((8, 12, 3), dtype="uint8")},
            "rec_texts": texts, "rec_scores": scores, "rec_polys": [array(p, dtype="int16") for p in polygons]}


class SnapshotTests(TestCase):
    def test_preserves_backend_order_original_text_confidence_and_polygon_boundaries(self):
        raw = paddle_result([" 价税合计：１２８．５０ ", "\u2003"], [1.0, 0.0], [LOWER_RIGHT, UPPER_LEFT])
        snapshot = snapshot_from_result(raw, SIZE, {}, 1.25)
        self.assertEqual([line.text for line in snapshot.lines], raw["rec_texts"])
        self.assertEqual([line.confidence for line in snapshot.lines], raw["rec_scores"])
        self.assertEqual([line.polygon for line in snapshot.lines], [LOWER_RIGHT, UPPER_LEFT])
        self.assertEqual(snapshot.image_size, SIZE)
        self.assertEqual(OCRSnapshot.from_dict(asdict(snapshot)), snapshot)

    def test_bad_frame_shape_lengths_confidence_and_polygon_are_rejected(self):
        with self.assertRaises(OCRContractError):
            snapshot_from_result(paddle_result([], [], []), (8, 12), {}, 0)
        with self.assertRaises(ValueError):
            snapshot_from_result(paddle_result(["TOTAL"], [], [UPPER_LEFT]), SIZE, {}, 0)
        invalid_shape = ((0, 0), (4, 0), (4, 3))
        invalid_outside = ((0, 0), (13, 0), (13, 3), (0, 3))
        invalid_flat = ((0, 1), (1, 1), (2, 1), (3, 1))
        for score, polygon in ((float("nan"), UPPER_LEFT), (1.1, UPPER_LEFT), (-0.1, UPPER_LEFT),
                               (0.5, invalid_shape), (0.5, invalid_outside), (0.5, invalid_flat)):
            with self.subTest(score=score, polygon=polygon), self.assertRaises(OCRContractError):
                snapshot_from_result(paddle_result(["TOTAL"], [score], [polygon]), SIZE, {}, 0)

    def test_reads_archived_snapshot_without_claiming_a_coordinate_frame(self):
        raw = {"lines": [{"text": "TOTAL 12.00", "confidence": 0.9, "polygon": [list(p) for p in UPPER_LEFT]}],
               "model_files_sha256": {}, "prediction_ms": 1.0}
        snapshot = OCRSnapshot.from_dict(raw)
        self.assertIsNone(snapshot.metadata())
        self.assertEqual(snapshot.lines[0].polygon, UPPER_LEFT)

    def test_exif_rotation_maps_pixel_content_to_original_display_frame(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "exif.png"
            base = Image.new("RGB", (3, 2), "black")
            base.putpixel((0, 0), (255, 80, 0))
            for value, size, position in ((6, (2, 3), (0, 1)), (2, (3, 2), (0, 2))):
                with self.subTest(orientation=value):
                    exif = Image.Exif()
                    exif[274] = value
                    base.save(path, exif=exif)
                    raster, actual_size = paddle_input(path)
                    self.assertEqual(actual_size, size)
                    self.assertEqual(tuple(raster.shape[:2]), size[::-1])
                    self.assertEqual(tuple(raster[position]), (0, 80, 255))


class Backend:
    predict_calls = 0
    runtime = {"device": "fixture"}

    def __init__(self, result):
        self.result = result

    def recognize(self, path):
        self.predict_calls += 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class ContractHTTPTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "contract.sqlite3"
        image = BytesIO()
        Image.new("RGB", SIZE).save(image, format="PNG")
        self.sample = image.getvalue()

    def test_empty_OCR_is_a_valid_shared_snapshot(self):
        snapshot = snapshot_from_result(paddle_result([], [], []), SIZE, {}, 1.0)
        backend = Backend(snapshot)
        with patch("multimopaas.api.PaddleCPU", return_value=backend), TestClient(create_app(self.db, ROOT)) as client:
            upload = client.post("/v1/documents", files={"file": ("empty.png", self.sample, "image/png")})
            self.assertEqual(upload.status_code, 201)
            original = upload.json()
            path = f"/v1/documents/{original['document_id']}"
            fields = client.get(path + "/fields").json()
            answer = client.post(path + "/questions", json={"question": "含税合计是多少？"}).json()
            self.assertTrue(all(item["status"] == "missing" and item["evidence"] == [] for item in fields["fields"].values()))
            self.assertEqual((answer["status"], answer["answer"], answer["evidence"]), ("missing", None, []))
            for result in (fields, answer):
                self.assertEqual(result["document_id"], original["document_id"])
                self.assertEqual(result["ocr_snapshot"], original["ocr_snapshot"])
            self.assertEqual(client.get("/health").json()["ocr_predict_calls"], 1)

    def test_invalid_inputs_do_not_reach_backend(self):
        animated = BytesIO()
        first = Image.new("RGB", SIZE)
        first.save(animated, format="PNG", save_all=True, append_images=[Image.new("RGB", SIZE, "white")])
        with patch("multimopaas.api.PaddleCPU") as factory, TestClient(create_app(self.db, ROOT)) as client:
            for data, code in ((b"bad image", "invalid_image"), (animated.getvalue(), "unsupported_image")):
                response = client.post("/v1/documents", files={"file": ("image.png", data, "image/png")})
                self.assertEqual(response.status_code, 415)
                self.assertEqual(response.json()["error"]["code"], code)
            factory.assert_not_called()

    def test_backend_errors_or_incompatible_result_do_not_save_document(self):
        for result in (RuntimeError("backend failed"), OCRSnapshot((), {}, 1.0, (8, 12)), OCRSnapshot((), {}, 1.0)):
            backend = Backend(result)
            with self.subTest(result=result), patch("multimopaas.api.PaddleCPU", return_value=backend), TestClient(
                create_app(self.db, ROOT)
            ) as client:
                response = client.post("/v1/documents", files={"file": ("image.png", self.sample, "image/png")})
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json()["error"]["code"], "ocr_failed")
                self.assertEqual(client.get("/health").json()["ocr_predict_calls"], 1)
        with Store(self.db).connect() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM documents").fetchone()[0], 0)
