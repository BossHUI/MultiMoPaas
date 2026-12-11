"""Rehearse a guarded promotion and verify the rollback over HTTP."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from check_receipt_http import ROOT, server
from receipt_eval_data import write_json

GATE = ROOT / "scripts/release_receipts.py"
BASELINE = "receipt-rules-v1"
CANDIDATE = "receipt-rules-v2"


def run_gate(action, path, state, ticket_path, baseline=None, candidate=None):
    command = [sys.executable, str(GATE), action, "--output", str(path), "--state", str(state),
               "--feedback", str(ticket_path)]
    if action == "promote":
        command.extend(("--baseline", str(baseline), "--candidate", str(candidate)))
    completed = subprocess.run(command, cwd=ROOT, check=False)
    result = json.loads(path.read_text(encoding="utf-8"))
    if action == "rollback":
        completed.check_returncode()
    else:
        assert completed.returncode == (0 if result["passed"] else 1)
    return result


def replay(ticket, database, state, output, label, version, expected):
    with server(database, output / f"{label}-server.log", ROOT / ".ocr-models",
                release_file=state) as (client, pid):
        path = f"/v1/documents/{ticket['upload']['document_id']}"
        field_resp = client.get(path + "/fields").raise_for_status()
        qa_resp = client.post(path + "/questions", json={"question": ticket["question"]["question"]}).raise_for_status()
        fields, answer = field_resp.json(), qa_resp.json()
        health = client.get("/health").raise_for_status().json()
        total = fields["fields"][ticket["field"]]
        assert fields["version"] == answer["version"] == version
        assert fields["ocr_version"] == answer["ocr_version"] == ticket["upload"]["ocr_version"]
        assert (total["status"], total["value"]) == (answer["status"], answer["answer"]) == expected
        assert total["evidence"] == answer["evidence"]
        assert field_resp.headers["X-Request-ID"] == fields["request_id"]
        assert qa_resp.headers["X-Request-ID"] == answer["request_id"]
        assert health["ocr_predict_calls"] == 0
        report = {"server_pid": pid, "fields": fields, "qa": answer, "health": health}
        write_json(output / f"{label}.json", report)
        print(f"{label}: HTTP 200, {version}, {expected}, ocr_predict_calls=0", flush=True)
        return report


def rehearse(output, state, baseline, candidate, database, ticket_path):
    ticket = json.loads(ticket_path.read_text(encoding="utf-8"))
    output.mkdir(parents=True, exist_ok=True)
    original = ticket["original_response"]["fields"][ticket["field"]]
    before = (original["status"], original["value"])
    corrected = (ticket["expected"]["status"], ticket["expected"]["value"])

    timeline = {}
    run_gate("rollback", output / "baseline-select.json", state, ticket_path)
    timeline["before"] = replay(ticket, database, state, output, "before", BASELINE, before)
    # Baseline-vs-baseline is a real measured negative control with no feedback-case improvement.
    failure = run_gate("promote", output / "negative-control.json", state, ticket_path, baseline, baseline)
    assert not failure["passed"] and not failure["checks"]["development_feedback_case_fixed"]
    assert failure["active_before"] == failure["active_after"] == BASELINE
    try:
        promotion = run_gate("promote", output / "decision.json", state, ticket_path, baseline, candidate)
        timeline["promoted"] = promotion["passed"]
        if promotion["passed"]:
            assert promotion["active_after"] == CANDIDATE
            timeline["candidate"] = replay(ticket, database, state, output, "active-candidate", CANDIDATE, corrected)
        else:
            assert promotion["active_before"] == promotion["active_after"] == BASELINE
            timeline["after_rejection"] = replay(ticket, database, state, output, "after-rejection", BASELINE, before)
    finally:
        run_gate("rollback", output / "rollback.json", state, ticket_path)
        timeline["after_rollback"] = replay(ticket, database, state, output, "after-rollback", BASELINE, before)
        write_json(output / "rehearsal.json", timeline)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    phase = ROOT / "artifacts/phase4"
    parser.add_argument("--baseline", type=Path, default=phase / "baseline")
    parser.add_argument("--candidate", type=Path, default=phase / "candidate")
    parser.add_argument("--database", type=Path, default=phase / "feedback.sqlite3")
    parser.add_argument("--feedback", type=Path, default=phase / "target-feedback.json")
    parser.add_argument("--state", type=Path, default=ROOT / ".service-data/receipt-release.json")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    rehearse(*(getattr(args, name).resolve() for name in ("output", "state", "baseline", "candidate", "database", "feedback")))
