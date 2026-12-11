"""Exercise the receipt API through localhost HTTP using the real Paddle CPU backend."""

import argparse
import json
import os
import socket
import sqlite3
import subprocess
import sys
from contextlib import closing, contextmanager
from functools import partial
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import UUID, uuid4

import httpx
from PIL import Image
from receipt_eval_data import bbox_iou

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "samples/ocr/receipt-001.png"


@contextmanager
def server(db, log, models, *, project=ROOT, rules_version=None, release_file=None,
           app_module="multimopaas.api:app", extra_env=None):
    cache = ROOT / ".ocr-runtime"
    cache.mkdir(exist_ok=True)
    environment = {
        **os.environ,
        "USERPROFILE": str(cache),
        "PADDLE_PDX_CACHE_HOME": str(cache / "paddlex"),
        "MULTIMOPAAS_DB": str(db),
        "MULTIMOPAAS_MODELS": str(models),
        "PYTHONUNBUFFERED": "1",
    }
    if rules_version is not None:
        environment["MULTIMOPAAS_RULES_VERSION"] = rules_version
    if release_file is not None:
        environment.pop("MULTIMOPAAS_RULES_VERSION", None)
        environment["MULTIMOPAAS_RELEASE_FILE"] = str(release_file)
    environment.update(extra_env or {})
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with log.open("w", encoding="utf-8") as output, httpx.Client(
        base_url=f"http://127.0.0.1:{port}", timeout=90, trust_env=False,
    ) as client:
        process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", app_module, "--host", "127.0.0.1", "--port", str(port)],
            cwd=project, env=environment, stdout=output, stderr=subprocess.STDOUT,
        )
        try:
            deadline = monotonic() + 20
            while monotonic() < deadline and process.poll() is None:
                try:
                    if client.get("/health", timeout=1).is_success:
                        break
                except httpx.TransportError:
                    pass
                sleep(0.1)
            else:
                raise RuntimeError(f"Server did not start. See {log}")
            yield client, process.pid
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=15)


def sample_image(with_exif):
    if not with_exif:
        return SAMPLE.read_bytes(), "sample.png", "image/png"
    with Image.open(SAMPLE) as image:
        exif = Image.Exif()
        exif[274] = 6
        buffer = BytesIO()
        image.transpose(Image.Transpose.ROTATE_90).save(buffer, format="JPEG", quality=96, exif=exif)
    return buffer.getvalue(), "sample-exif-6.jpg", "image/jpeg"


def verify_snapshot(snapshot, source, sample):
    """Compare the recovered positions with the authorized flat receipt fixture."""
    reference = json.loads((ROOT / "artifacts/phase0/receipt-001.json").read_text(encoding="utf-8"))
    expected = reference["first_prediction"]
    lines = snapshot["lines"]
    size = [reference["input"][key] for key in ("width", "height")]
    assert snapshot["image_size"] == size == [source["width"], source["height"]]
    assert [line["text"] for line in lines] == [line["text"] for line in expected]

    def box(line):
        xs, ys = zip(*line["polygon"])
        return min(xs), min(ys), max(xs), max(ys)

    overlaps = []
    for line, reference_line in zip(lines, expected, strict=True):
        left, top, right, bottom = box(line)
        assert 0 <= left < right <= size[0] and 0 <= top < bottom <= size[1]
        assert 0 <= line["confidence"] <= 1
        overlap = bbox_iou(box(line), box(reference_line))
        assert overlap >= 0.75, (line["text"], overlap)
        overlaps.append({"text": line["text"], "reference_iou": overlap})
    with Image.open(BytesIO(sample)) as image:
        encoded_size = list(image.size)
    assert encoded_size == (size[::-1] if source["exif_orientation"] == 6 else size)
    return {"encoded_size": encoded_size, "display_size": size, "exif_orientation": source["exif_orientation"],
            "reference_polygon_iou": overlaps, "snapshot": snapshot}


def checked_request(report, client, label, method, path, expected_status, **kwargs):
    response = client.request(method, path, **kwargs)
    try:
        body = response.json()
    except ValueError as error:
        raise AssertionError(f"{label}: HTTP {response.status_code} {response.text}") from error
    report[label] = {"http_status": response.status_code, "body": body}
    assert response.status_code == expected_status, (label, response.status_code, body)
    assert response.headers["X-Request-ID"] == body["request_id"]
    assert str(UUID(body["request_id"])) == body["request_id"]
    print(f"{label}: HTTP {response.status_code}, request_id={body['request_id']}")
    return body


def check(output_dir, database, *, with_exif=False):
    models = ROOT / ".ocr-models"
    sample, filename, media_type = sample_image(with_exif)
    report = {}
    call = partial(checked_request, report)

    def upload(client, label, data, status):
        return call(client, label, "POST", "/v1/documents", status, files={"file": (filename, data, media_type)})

    with server(database, output_dir / "server.log", models) as (client, first_pid):
        assert call(client, "health_before", "GET", "/health", 200)["ocr_predict_calls"] == 0
        uploaded = upload(client, "upload", sample, 201)
        document_id = uploaded["document_id"]
        frame = uploaded["ocr_snapshot"]
        assert frame["contract"] == "ocr-snapshot-v1" and frame["coordinate_space"] == "original_display_pixels"
        assert frame["reading_order"] == "backend"
        assert call(client, "health_after_upload", "GET", "/health", 200)["ocr_predict_calls"] == 1
        base = f"/v1/documents/{document_id}"
        fields = call(client, "fields", "GET", f"{base}/fields", 200)
        for name, value in {"date": "2026-12-10", "document_id": "DEMO-001", "total_including_tax": "128.50"}.items():
            assert fields["fields"][name]["value"] == value
        question = {"question": "含税合计是多少？"}
        answer = call(client, "question", "POST", f"{base}/questions", 200, json=question)
        assert answer["answer"] == "128.50"
        assert answer["evidence"] == fields["fields"]["total_including_tax"]["evidence"]
        assert uploaded["ocr_version"] == fields["ocr_version"] == answer["ocr_version"]
        assert all(item["document_id"] == document_id and item["ocr_snapshot"] == frame for item in (fields, answer))
        corrections = {
            "field_feedback": {"target_request_id": fields["request_id"], "field": "total_including_tax"},
            "answer_feedback": {"target_request_id": answer["request_id"]},
        }
        for label, target in corrections.items():
            feedback = call(client, label, "POST", "/v1/feedback", 201,
                            json={"document_id": document_id, "correction": "128.50", **target})
            assert feedback["target_request_id"] == target["target_request_id"]
            assert feedback["version"] == fields["version"] and feedback["ocr_version"] == fields["ocr_version"]

        invalid = upload(client, "invalid_image", b"not an image", 415)
        assert invalid["error"]["code"] == "invalid_image"
        oversize = upload(client, "oversize_file", b"\0" * (8 * 1024 * 1024 + 1), 413)
        assert oversize["error"]["code"] == "image_too_large"
        oversize_body = upload(client, "oversize_body", b"\0" * (9 * 1024 * 1024), 413)
        assert oversize_body["error"]["code"] == "body_too_large"
        chunks = (b"\0" * (1024 * 1024) for _ in range(9))
        streamed = call(client, "oversize_chunked_body", "POST", "/v1/documents", 413, content=chunks)
        assert streamed["error"]["code"] == "body_too_large"
        pixels = BytesIO()
        Image.new("1", (4001, 4000)).save(pixels, format="PNG")
        assert upload(client, "oversize_pixels", pixels.getvalue(), 413)["error"]["code"] == "image_too_large"
        missing = f"/v1/documents/{uuid4()}"
        assert call(client, "missing_document", "GET", f"{missing}/fields", 404)["error"]["code"] == "document_not_found"
        call(client, "missing_document_question", "POST", f"{missing}/questions", 404, json=question)
        call(client, "invalid_question", "POST", f"{base}/questions", 422, json={"question": "  "})
        call(client, "invalid_feedback_target", "POST", "/v1/feedback", 404, json={
            "document_id": document_id, "target_request_id": str(uuid4()), "correction": "128.50",
        })
        assert call(client, "health_after", "GET", "/health", 200)["ocr_predict_calls"] == 1

    with server(database, output_dir / "restart.log", models) as (client, restarted_pid):
        saved_fields = call(client, "restarted_fields", "GET", f"{base}/fields", 200)
        saved_answer = call(client, "restarted_question", "POST", f"{base}/questions", 200, json=question)
        assert saved_fields["fields"] == fields["fields"]
        assert saved_fields["ocr_version"] == uploaded["ocr_version"]
        assert saved_answer["answer"] == answer["answer"] and saved_answer["evidence"] == answer["evidence"]
        assert all(item["document_id"] == document_id and item["ocr_snapshot"] == frame for item in (saved_fields, saved_answer))
        assert call(client, "restarted_health", "GET", "/health", 200)["ocr_predict_calls"] == 0

    with server(database, output_dir / "ocr-failure.log", database.parent / "missing-models") as (client, _):
        failed = upload(client, "ocr_failed", sample, 503)
        assert failed["error"]["code"] == "ocr_failed"
        assert call(client, "read_during_ocr_failure", "GET", f"{base}/fields", 200)["fields"] == fields["fields"]

    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("SELECT count(*) FROM documents").fetchone() == (1,)
        raw, source, runtime = map(json.loads, connection.execute(
            "SELECT snapshot, source, runtime FROM documents WHERE id = ?", (document_id,),
        ).fetchone())
        assert connection.execute("SELECT content FROM document_images WHERE document_id = ?", (document_id,)).fetchone() == (sample,)
        for item in answer["evidence"]:
            assert item["line"] == raw["lines"][item["line_index"]]
        report["ocr_contract"] = verify_snapshot(raw, source, sample)
        report["ocr_contract"]["preprocessing"] = runtime["preprocessing"]
        links = connection.execute("""
            SELECT f.id, target.id, target.scene, target.version, target.document_id, doc.ocr_version, f.correction
            FROM feedback f JOIN requests target ON target.id = f.target_request_id
            JOIN documents doc ON doc.id = target.document_id ORDER BY target.scene
        """).fetchall()
        assert len(links) == 2
        for feedback_id, target_id, scene, version, doc, ocr_version, correction in links:
            saved = report["field_feedback" if scene == "fields" else "answer_feedback"]["body"]
            assert (feedback_id, target_id, version, doc, ocr_version, correction) == (
                saved["feedback_id"], saved["target_request_id"], saved["version"],
                document_id, uploaded["ocr_version"], "128.50",
            )
    report["verification"] = {"initial_pid": first_pid, "restarted_pid": restarted_pid, "persisted_feedback_count": len(links)}
    (output_dir / "http-results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def check_blank(output_dir, database):
    image = BytesIO()
    Image.new("RGB", (720, 360), "white").save(image, "PNG")
    report = {}
    call = partial(checked_request, report)
    with server(database, output_dir / "blank-server.log", ROOT / ".ocr-models") as (client, _):
        uploaded = call(client, "blank_upload", "POST", "/v1/documents", 201,
                        files={"file": ("blank.png", image.getvalue(), "image/png")})
        route = f"/v1/documents/{uploaded['document_id']}"
        fields = call(client, "blank_fields", "GET", route + "/fields", 200)
        answer = call(client, "blank_answer", "POST", route + "/questions", 200, json={"question": "含税合计是多少？"})
        assert all(item["status"] == "missing" and item["evidence"] == [] for item in fields["fields"].values())
        assert answer["status"] == "missing" and answer["answer"] is None and answer["evidence"] == []
        assert all(item["document_id"] == uploaded["document_id"] and item["ocr_snapshot"] == uploaded["ocr_snapshot"]
                   for item in (fields, answer))
        assert call(client, "blank_health", "GET", "/health", 200)["ocr_predict_calls"] == 1
    with closing(sqlite3.connect(database)) as connection:
        raw, = connection.execute("SELECT snapshot FROM documents WHERE id = ?", (uploaded["document_id"],)).fetchone()
        report["snapshot"] = json.loads(raw)
        assert report["snapshot"]["lines"] == [] and report["snapshot"]["image_size"] == [720, 360]
    (output_dir / "blank-results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/phase2")
    fixture = parser.add_mutually_exclusive_group()
    fixture.add_argument("--exif-test", action="store_true", help="Upload a sideways JPEG with EXIF orientation 6")
    fixture.add_argument("--blank-test", action="store_true", help="Verify a real CPU model result for a blank page")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    data_dir = ROOT / ".service-data"
    data_dir.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=data_dir, prefix="http-check-") as scratch:
        database = Path(scratch) / "receipts.sqlite3"
        if args.blank_test:
            check_blank(args.output, database)
        else:
            check(args.output, database, with_exif=args.exif_test)
