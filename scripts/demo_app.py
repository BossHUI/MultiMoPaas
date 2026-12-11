"""Serve the local demonstration alongside the existing receipt API."""

import json
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from multimopaas.api import app

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "artifacts" / "phase4"
REPORTS = {
    "comparison": ARCHIVE / "report.md",
    "gate": ARCHIVE / "release" / "decision.json",
    "rollback": ARCHIVE / "release" / "rehearsal.json",
}


@app.get("/", include_in_schema=False)
def demo_home():
    return RedirectResponse("/demo/")


@app.get("/demo-assets/receipt.png", include_in_schema=False)
def demo_sample():
    return FileResponse(ROOT / "samples" / "ocr" / "receipt-001.png", media_type="image/png")


@app.get("/demo-assets/evaluation", include_in_schema=False)
def archived_evaluation():
    decision = json.loads(REPORTS["gate"].read_text(encoding="utf-8"))
    return {key: decision[key] for key in ("quality", "changes", "p95", "rules_versions", "passed")}


@app.get("/demo-assets/reports/{name}", include_in_schema=False)
def demo_report(name: str):
    if name not in REPORTS:
        raise HTTPException(404, "Report not found")
    return FileResponse(REPORTS[name])


app.mount("/demo", StaticFiles(directory=ROOT / "demo", html=True), name="demo")
