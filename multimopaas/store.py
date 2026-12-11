"""SQLite persistence for OCR snapshots, requests and corrections."""

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import uuid4

from .ocr import OCRSnapshot
from .review import PRIORITIES, TOTAL

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    ocr_version TEXT NOT NULL,
    snapshot TEXT NOT NULL,
    source TEXT NOT NULL,
    runtime TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS requests (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES documents(id),
    scene TEXT NOT NULL CHECK (scene IN ('upload', 'fields', 'questions', 'feedback')),
    version TEXT NOT NULL,
    question TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS feedback (
    id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL UNIQUE REFERENCES requests(id),
    target_request_id TEXT NOT NULL REFERENCES requests(id),
    field TEXT,
    correction TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS request_results (
    request_id TEXT PRIMARY KEY REFERENCES requests(id),
    response TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS document_images (
    document_id TEXT PRIMARY KEY REFERENCES documents(id),
    media_type TEXT NOT NULL,
    content BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS reviews (
    id TEXT PRIMARY KEY,
    target_request_id TEXT NOT NULL REFERENCES requests(id),
    target_field TEXT,
    feedback_id TEXT UNIQUE REFERENCES feedback(id),
    auto_key TEXT UNIQUE,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'reviewed')),
    flags TEXT NOT NULL,
    priority INTEGER NOT NULL,
    decision TEXT CHECK (decision IN ('confirmed', 'rejected')),
    confirmed_value TEXT,
    reason TEXT,
    reviewed_at TEXT,
    decided_request_id TEXT UNIQUE,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS reviews_queue ON reviews(status, priority, created_at, id);
CREATE INDEX IF NOT EXISTS reviews_target ON reviews(target_request_id);
INSERT INTO reviews (id, target_request_id, target_field, feedback_id, flags, priority, created_at)
    SELECT f.id, f.target_request_id, f.field, f.id, '["feedback"]', 4, f.created_at
    FROM feedback f WHERE NOT EXISTS (SELECT 1 FROM reviews rv WHERE rv.feedback_id = f.id)
    ON CONFLICT(feedback_id) DO NOTHING;
"""

REVIEW_SELECT = """SELECT rv.id AS review_id, rv.target_request_id, rv.target_field, rv.feedback_id,
        rv.status, rv.flags, rv.priority, rv.decision, rv.confirmed_value, rv.reason, rv.reviewed_at,
        rv.decided_request_id, rv.created_at, target.document_id, target.scene, target.question,
        target.version, d.ocr_version, f.correction AS proposed_correction,
        EXISTS (SELECT 1 FROM document_images i WHERE i.document_id = d.id) AS has_image
    FROM reviews rv JOIN requests target ON target.id = rv.target_request_id
    JOIN documents d ON d.id = target.document_id
    LEFT JOIN feedback f ON f.id = rv.feedback_id"""


@dataclass(frozen=True)
class Document:
    id: str
    ocr_version: str
    snapshot: OCRSnapshot


class Store:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            with connection:
                yield connection

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            connection.executescript(SCHEMA)

    @staticmethod
    def _record_request(connection, request_id, document_id, scene, version, question=None):
        connection.execute(
            "INSERT INTO requests (id, document_id, scene, version, question) VALUES (?, ?, ?, ?, ?)",
            (request_id, document_id, scene, version, question),
        )

    def save_document(self, document, request_id, source, runtime, *, image=None):
        with self.connect() as connection:
            connection.execute(
                "INSERT INTO documents (id, ocr_version, snapshot, source, runtime) VALUES (?, ?, ?, ?, ?)",
                (
                    document.id, document.ocr_version, json.dumps(asdict(document.snapshot)),
                    json.dumps(source), json.dumps(runtime),
                ),
            )
            self._record_request(connection, request_id, document.id, "upload", document.ocr_version)
            if image is not None:
                connection.execute("INSERT INTO document_images VALUES (?, ?, ?)", (document.id, *image))

    def get_document(self, document_id):
        with self.connect() as connection:
            row = connection.execute(
                "SELECT ocr_version, snapshot FROM documents WHERE id = ?", (document_id,)
            ).fetchone()
        if row is None:
            return None
        return Document(document_id, row["ocr_version"], OCRSnapshot.from_dict(json.loads(row["snapshot"])))

    def record_read(self, request_id, document_id, scene, version, question=None, *, response=None, review_flags=()):
        with self.connect() as connection:
            self._record_request(connection, request_id, document_id, scene, version, question)
            if response is not None:
                connection.execute("INSERT INTO request_results VALUES (?, ?)", (request_id, json.dumps(response)))
            if review_flags:
                connection.execute(
                    """INSERT INTO reviews (id, target_request_id, target_field, auto_key, flags, priority)
                       VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(auto_key) DO NOTHING""",
                    (str(uuid4()), request_id, TOTAL, f"{document_id}:{version}", json.dumps(review_flags),
                     min(PRIORITIES[flag] for flag in review_flags)),
                )

    def feedback_target(self, document_id, target_request_id):
        with self.connect() as connection:
            return connection.execute(
                """SELECT requests.scene, requests.version, requests.question, documents.ocr_version, rr.response
                   FROM requests JOIN documents ON documents.id = requests.document_id
                   LEFT JOIN request_results rr ON rr.request_id = requests.id
                   WHERE requests.id = ? AND requests.document_id = ?
                     AND requests.scene IN ('fields', 'questions')""",
                (target_request_id, document_id),
            ).fetchone()

    def save_feedback(self, feedback_id, request_id, target_request_id, document_id, field, correction, version,
                      *, review_field=None, review_flags=("feedback",)):
        with self.connect() as connection:
            self._record_request(connection, request_id, document_id, "feedback", version)
            connection.execute(
                "INSERT INTO feedback (id, request_id, target_request_id, field, correction) VALUES (?, ?, ?, ?, ?)",
                (feedback_id, request_id, target_request_id, field, correction),
            )
            existing = connection.execute(
                """UPDATE reviews SET feedback_id = ? WHERE target_request_id = ? AND target_field = ?
                   AND auto_key IS NOT NULL AND feedback_id IS NULL AND status = 'pending' RETURNING id""",
                (feedback_id, target_request_id, review_field),
            ).fetchone()
            if existing:
                return existing["id"]
            connection.execute(
                """INSERT INTO reviews (id, target_request_id, target_field, feedback_id, flags, priority)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (feedback_id, target_request_id, review_field, feedback_id, json.dumps(review_flags),
                 min(PRIORITIES[flag] for flag in review_flags)),
            )
            return feedback_id

    def list_reviews(self, status, limit, offset):
        with self.connect() as connection:
            return connection.execute(
                REVIEW_SELECT + " WHERE rv.status = ? ORDER BY rv.priority, rv.created_at, rv.id LIMIT ? OFFSET ?",
                (status, limit, offset),
            ).fetchall()

    def get_review(self, review_id):
        with self.connect() as connection:
            return connection.execute(REVIEW_SELECT + " WHERE rv.id = ?", (review_id,)).fetchone()

    def review_image(self, review_id):
        with self.connect() as connection:
            return connection.execute(
                """SELECT i.media_type, i.content FROM reviews rv
                   JOIN requests target ON target.id = rv.target_request_id
                   JOIN document_images i ON i.document_id = target.document_id WHERE rv.id = ?""",
                (review_id,),
            ).fetchone()

    def decide_review(self, review_id, request_id, decision, value, reason):
        with self.connect() as connection:
            return connection.execute(
                """UPDATE reviews SET status = 'reviewed', decision = ?, confirmed_value = ?, reason = ?,
                   decided_request_id = ?, reviewed_at = CURRENT_TIMESTAMP
                   WHERE id = ? AND status = 'pending' RETURNING id""",
                (decision, value, reason, request_id, review_id),
            ).fetchone() is not None
