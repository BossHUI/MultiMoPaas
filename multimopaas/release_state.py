"""Active receipt rules for local service startup."""

import hashlib
import json
import os
from pathlib import Path

from .receipt import BASELINE_RULES, RULES_VERSIONS

DEFAULT_STATE = Path(".service-data/receipt-release.json")


def service_source_id(project: Path) -> str:
    files = {
        path.relative_to(project).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted((project / "multimopaas").glob("*.py"))
    }
    return "sha256:" + hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def read_active(path: Path) -> str:
    if not path.exists():
        return BASELINE_RULES
    return checked_version(json.loads(path.read_text(encoding="utf-8"))["rules_version"])


def checked_version(version: str) -> str:
    if version not in RULES_VERSIONS:
        raise ValueError(f"Unknown receipt rule version: {version}")
    return version


def startup_rules() -> str:
    override = os.environ.get("MULTIMOPAAS_RULES_VERSION")
    if override:
        return checked_version(override)
    path = Path(os.environ.get("MULTIMOPAAS_RELEASE_FILE", DEFAULT_STATE))
    version = read_active(path)
    if version != BASELINE_RULES:
        active = json.loads(path.read_text(encoding="utf-8"))
        if active["service_source_id"] != service_source_id(Path(__file__).resolve().parents[1]):
            raise ValueError("Active receipt rule source differs from the evaluated candidate")
    return version
