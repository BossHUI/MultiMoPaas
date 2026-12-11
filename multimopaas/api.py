"""Local FastAPI service for the shared receipt workflow."""

import hashlib
import json
import logging
import os
from contextlib import asynccontextmanager
from dataclasses import asdict
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from time import perf_counter
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from .image_frame import display_frame
from .ocr import OCRBackend, OCRContractError
from .paddle_backend import PaddleCPU
from .receipt import BASELINE_RULES, answer_question, extract_fields
from .release_state import checked_version, startup_rules
from .review import TOTAL, arithmetic_hint, column_candidates, ocr_ref, triage
from .store import Document, Store

LOG = logging.getLogger("uvicorn.error")
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGE_PIXELS = 16_000_000
MAX_UPLOAD_BODY = MAX_IMAGE_BYTES + 64 * 1024
MAX_JSON_BODY = 32 * 1024
IMAGE_SUFFIXES = {"PNG": ".png", "JPEG": ".jpg", "BMP": ".bmp", "WEBP": ".webp"}
IMAGE_MEDIA_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".bmp": "image/bmp", ".webp": "image/webp"}


class QuestionInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    question: str = Field(min_length=1, max_length=500)


class FeedbackInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    document_id: UUID
    target_request_id: UUID
    field: Literal["date", "document_id", "total_including_tax"] | None = None
    correction: str = Field(min_length=1, max_length=2000)


class ReviewDecisionInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    decision: Literal["confirmed", "rejected"]
    reason: str = Field(min_length=1, max_length=2000)
    correction: str | None = Field(default=None, min_length=1, max_length=2000)


def review_metadata(row):
    result = dict(row)
    result["flags"] = json.loads(result["flags"])
    result["has_image"] = bool(result["has_image"])
    return result


def original_result(target, document, field):
    if target["response"] is not None:
        response = json.loads(target["response"])
        origin = "recorded"
    else:
        fields = extract_fields(document.snapshot, rules_version=target["version"])
        if target["scene"] == "fields":
            response = {"fields": {field: asdict(fields[field])}}
        else:
            response = asdict(answer_question(target["question"], fields))
        origin = "reconstructed"
    if target["scene"] == "fields":
        selected = response["fields"][field]
    else:
        field = response["field"]
        selected = {"status": response["status"], "value": response["answer"], "evidence": response["evidence"]}
    return {**selected, "field": field, "origin": origin}


def problem(status, code, message):
    return HTTPException(status, {"code": code, "message": message})


def error_response(request, status, code, message, headers=None):
    request.state.failure = code
    return JSONResponse(
        {"request_id": request.state.request_id, "error": {"code": code, "message": message}},
        status_code=status, headers=headers,
    )


class BoundedPostBody:
    """Bound the body before multipart or JSON parsing."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST":
            return await self.app(scope, receive, send)

        request = Request(scope, receive)
        limit = MAX_UPLOAD_BODY if request.url.path == "/v1/documents" else MAX_JSON_BODY
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > limit:
                response = error_response(request, 413, "body_too_large", "Request body exceeds the endpoint limit.")
                return await response(scope, receive, send)
            body.extend(chunk)

        async def replay_body():
            nonlocal body
            if body is not None:
                payload = bytes(body)
                body = None
                return {"type": "http.request", "body": payload, "more_body": False}
            return await receive()

        return await self.app(scope, replay_body, send)


def validate_image(data: bytes):
    if len(data) > MAX_IMAGE_BYTES:
        raise problem(413, "image_too_large", "Image exceeds the 8 MiB file limit.")
    try:
        with Image.open(BytesIO(data)) as image:
            suffix = IMAGE_SUFFIXES.get(image.format)
            if suffix is None or getattr(image, "n_frames", 1) != 1:
                raise problem(415, "unsupported_image", "Use a single-frame PNG, JPEG, BMP or WebP image.")
            width, height = image.size
            if width * height > MAX_IMAGE_PIXELS:
                raise problem(413, "image_too_large", "Image exceeds the 16,000,000-pixel limit.")
            image.load()
            (width, height), orientation = display_frame(image)
    except Image.DecompressionBombError as error:
        raise problem(413, "image_too_large", "Image exceeds the decoded pixel limit.") from error
    except (OSError, SyntaxError, ValueError) as error:
        raise problem(415, "invalid_image", "Uploaded bytes could not be decoded as an image.") from error
    return suffix, {"width": width, "height": height, "exif_orientation": orientation,
                    "sha256": hashlib.sha256(data).hexdigest()}


class OCRWorker:
    def __init__(self, models: Path, backend_factory=None):
        self.models = models
        self.backend_factory = backend_factory or PaddleCPU
        self.backend: OCRBackend | None = None
        self.lock = Lock()

    @property
    def predict_calls(self):
        return self.backend.predict_calls if self.backend is not None else 0

    def recognize(self, path: Path, request: Request, image_size: tuple[int, int]):
        with self.lock:
            request.state.backend = "paddle_cpu"
            before = self.predict_calls
            started = perf_counter()
            try:
                if self.backend is None:
                    self.backend = self.backend_factory(self.models)
                snapshot = self.backend.recognize(path)
                if snapshot.image_size != image_size:
                    raise OCRContractError("Snapshot dimensions do not match the validated upload")
                return snapshot, self.backend.runtime
            except Exception as error:
                LOG.exception("OCR failed request_id=%s", request.state.request_id)
                raise problem(503, "ocr_failed", "The local OCR backend could not process the image.") from error
            finally:
                request.state.ocr_predict_calls = self.predict_calls - before
                request.state.ocr_ms = round((perf_counter() - started) * 1000, 3)


def create_app(db_path: Path, models: Path, rules_version: str = BASELINE_RULES, *, backend_factory=None) -> FastAPI:
    checked_version(rules_version)
    store = Store(db_path)
    worker = OCRWorker(models, backend_factory)

    @asynccontextmanager
    async def lifespan(app):
        store.initialize()
        yield

    app = FastAPI(title="MultiMoPaaS", lifespan=lifespan)
    app.add_middleware(BoundedPostBody)

    @app.middleware("http")
    async def trace_request(request: Request, call_next):
        request.state.request_id = str(uuid4())
        started = perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            LOG.exception("Request failed request_id=%s", request.state.request_id)
            response = error_response(request, 500, "internal_error", "The server could not complete the request.")
        response.headers["X-Request-ID"] = request.state.request_id
        LOG.info("%s", json.dumps({
            "request_id": request.state.request_id,
            "scene": getattr(request.scope.get("route"), "name", "upload" if request.url.path == "/v1/documents" else "http"),
            "document_id": getattr(request.state, "document_id", None),
            "backend": getattr(request.state, "backend", None),
            "status": response.status_code,
            "latency_ms": round((perf_counter() - started) * 1000, 3),
            "ocr_ms": getattr(request.state, "ocr_ms", None),
            "ocr_predict_calls": getattr(request.state, "ocr_predict_calls", 0),
            "failure": getattr(request.state, "failure", None),
        }))
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request, error):
        if isinstance(error.detail, dict):
            code, message = error.detail["code"], error.detail["message"]
        else:
            code, message = "http_error", str(error.detail)
        return error_response(request, error.status_code, code, message, error.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, error):
        return error_response(request, 422, "invalid_request", "Check the required fields and request format.")

    def document_for(request, document_id):
        request.state.document_id = str(document_id)
        document = store.get_document(str(document_id))
        if document is None:
            raise problem(404, "document_not_found", "No document matches that ID.")
        request.state.backend = "sqlite"
        return document

    def result_metadata(request, document):
        return {
            "request_id": request.state.request_id, "document_id": document.id,
            "ocr_version": document.ocr_version, "version": rules_version, "ocr_snapshot": document.snapshot.metadata(),
        }

    @app.get("/health")
    def health(request: Request):
        return {"status": "ok", "request_id": request.state.request_id, "ocr_predict_calls": worker.predict_calls}

    def persist_upload(request, data):
        suffix, source = validate_image(data)
        with TemporaryDirectory(dir=db_path.parent, prefix="image-") as folder:
            path = Path(folder) / f"input{suffix}"
            path.write_bytes(data)
            snapshot, runtime = worker.recognize(path, request, (source["width"], source["height"]))
        preprocessing = "original-image-v1" if source["exif_orientation"] == 1 else "exif-display-raster-v1"
        version_data = {"model_files_sha256": snapshot.model_files_sha256, "runtime": runtime,
                        "preprocessing": preprocessing}
        fingerprint = hashlib.sha256(json.dumps(version_data, sort_keys=True).encode()).hexdigest()
        document = Document(str(uuid4()), f"pp-ocrv5-mobile:{fingerprint}", snapshot)
        store.save_document(document, request.state.request_id, source, version_data,
                            image=(IMAGE_MEDIA_TYPES[suffix], data))
        request.state.document_id = document.id
        return {"document_id": document.id, "request_id": request.state.request_id, "ocr_version": document.ocr_version,
                "ocr_snapshot": snapshot.metadata()}

    @app.post("/v1/documents", status_code=201)
    async def upload(request: Request, file: Annotated[UploadFile, File()]):
        form = await request.form()
        if len(form.multi_items()) != 1:
            raise problem(422, "invalid_request", "Send exactly one file in the multipart field 'file'.")
        return await run_in_threadpool(persist_upload, request, await file.read(MAX_IMAGE_BYTES + 1))

    @app.get("/v1/documents/{document_id}/fields")
    def fields(request: Request, document_id: UUID):
        document = document_for(request, document_id)
        results = {name: asdict(result) for name, result in extract_fields(document.snapshot, rules_version=rules_version).items()}
        payload = {"fields": results}
        store.record_read(request.state.request_id, document.id, "fields", rules_version, response=payload,
                          review_flags=triage(document.snapshot, results[TOTAL]))
        return {**result_metadata(request, document), **payload}

    @app.post("/v1/documents/{document_id}/questions")
    def questions(request: Request, document_id: UUID, body: QuestionInput):
        document = document_for(request, document_id)
        answer = asdict(answer_question(body.question, extract_fields(document.snapshot, rules_version=rules_version)))
        flags = triage(document.snapshot, answer) if answer["field"] == TOTAL else ()
        store.record_read(request.state.request_id, document.id, "questions", rules_version, body.question,
                          response=answer, review_flags=flags)
        return {**result_metadata(request, document), **answer}

    @app.post("/v1/feedback", status_code=201)
    def feedback(request: Request, body: FeedbackInput):
        document_id, target_id = str(body.document_id), str(body.target_request_id)
        request.state.document_id = document_id
        request.state.backend = "sqlite"
        target = store.feedback_target(document_id, target_id)
        if target is None:
            raise problem(404, "feedback_target_not_found", "No field or question request matches that document and request ID.")
        if (body.field is not None) != (target["scene"] == "fields"):
            raise problem(422, "invalid_feedback", "Provide a field for extraction corrections and omit it for answer corrections.")
        document = document_for(request, body.document_id)
        original = original_result(target, document, body.field)
        flags = triage(document.snapshot, original) if original["field"] == TOTAL else []
        feedback_id = str(uuid4())
        review_id = store.save_feedback(feedback_id, request.state.request_id, target_id, document_id, body.field,
                                        body.correction, target["version"], review_field=original["field"],
                                        review_flags=flags or ["feedback"])
        return {
            "feedback_id": feedback_id, "document_id": document_id,
            "request_id": request.state.request_id, "target_request_id": target_id,
            "version": target["version"], "ocr_version": target["ocr_version"], "review_id": review_id,
        }

    def review_for(request, review_id):
        row = store.get_review(str(review_id))
        if row is None:
            raise problem(404, "review_not_found", "No review matches that ID.")
        request.state.document_id = row["document_id"]
        request.state.backend = "sqlite"
        return row

    @app.get("/v1/reviews")
    def list_reviews(request: Request, status: Literal["pending", "reviewed"] = "pending",
                     limit: Annotated[int, Query(ge=1, le=100)] = 30,
                     offset: Annotated[int, Query(ge=0)] = 0):
        request.state.backend = "sqlite"
        rows = store.list_reviews(status, limit + 1, offset)
        return {"request_id": request.state.request_id, "reviews": [review_metadata(row) for row in rows[:limit]],
                "next_offset": offset + limit if len(rows) > limit else None}

    @app.get("/v1/reviews/{review_id}")
    def review_detail(request: Request, review_id: UUID):
        row = review_for(request, review_id)
        document = document_for(request, row["document_id"])
        target = store.feedback_target(document.id, row["target_request_id"])
        original = original_result(target, document, row["target_field"])
        lines = [ocr_ref(index, line) for index, line in enumerate(document.snapshot.lines)]
        is_total = original["field"] == TOTAL
        return {"request_id": request.state.request_id, **review_metadata(row), "original_result": original,
                "ocr_snapshot": document.snapshot.metadata(),
                "ocr_lines": lines, "candidate_lines": column_candidates(document.snapshot) if is_total else [],
                "arithmetic_hint": arithmetic_hint(document.snapshot) if is_total else None}

    @app.get("/v1/reviews/{review_id}/image")
    def review_image(request: Request, review_id: UUID):
        review_for(request, review_id)
        saved = store.review_image(str(review_id))
        if saved is None:
            raise problem(404, "original_image_unavailable", "The original image was not retained for this document.")
        return Response(saved["content"], media_type=saved["media_type"],
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    @app.post("/v1/reviews/{review_id}/decision")
    def decide_review(request: Request, review_id: UUID, body: ReviewDecisionInput):
        review_for(request, review_id)
        if (body.decision == "confirmed") != (body.correction is not None):
            raise problem(422, "invalid_review_decision", "Provide a confirmed value for confirmation only.")
        if not store.decide_review(str(review_id), request.state.request_id, body.decision, body.correction, body.reason):
            raise problem(409, "review_already_closed", "This review has already been completed.")
        return {"request_id": request.state.request_id, **review_metadata(store.get_review(str(review_id)))}

    return app


app = create_app(
    Path(os.environ.get("MULTIMOPAAS_DB", ".service-data/receipts.sqlite3")),
    Path(os.environ.get("MULTIMOPAAS_MODELS", ".ocr-models")),
    startup_rules(),
)
