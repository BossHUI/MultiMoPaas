"""Compare evidence scorers on recorded receipt field and answer responses."""

import json
from pathlib import Path

from receipt_eval_data import EVIDENCE_V1, EVIDENCE_V2, evidence_matches, metric, sha256, write_json

SCORERS = (EVIDENCE_V1, EVIDENCE_V2)
SCORING_ID = "receipt-dual-v1"
TOTAL = "total_including_tax"
QUESTION_FIELDS = {"含税合计是多少？": TOTAL, "开票日期是什么？": "date"}


def score_item(expected, response, target, tax_values=(), *, value_key):
    actual = response["body"] if response and response["ok"] else {}
    refs = expected.get("evidence")
    citations = actual.get("evidence", [])
    value = actual.get(value_key)
    correct = actual.get("status") == expected["status"] and value == expected["value"]
    valid_tax = {tax for tax in tax_values if tax is not None and tax != expected["value"]}
    tax_case = target == TOTAL and expected["status"] == "ok" and bool(valid_tax)
    return {
        "target": target, "expected_status": expected["status"], "actual_status": actual.get("status"),
        "status_and_value_correct": correct,
        # None means the source supplied no gold evidence, whereas [] expects no citations.
        "required_evidence": bool(refs),
        "evidence_correct": {
            scorer: None if refs is None else bool(actual) and evidence_matches(refs, citations, scorer)
            for scorer in SCORERS
        },
        "tax_as_total": actual.get("status") == "ok" and value in valid_tax if tax_case else None,
    }


def score_sample(row, raw):
    supplied = raw["fields"]
    returned = supplied["body"]["fields"] if supplied and supplied["ok"] else {}
    questions = row["questions"]
    question_gold = {QUESTION_FIELDS[item["question"]]: item for item in questions if item["question"] in QUESTION_FIELDS}
    tax_values = [item["value"] for item in row.get("amount_candidates", []) if item["kind"] == "tax"]
    fields = {}
    for name, label in row["fields"].items():
        expected = dict(label)
        question = question_gold.get(name)
        if question and (question["status"], question["answer"]) == (label["status"], label["value"]):
            expected["evidence"] = question["evidence"]
        response = {"ok": True, "body": returned[name]} if name in returned else None
        fields[name] = score_item(expected, response, name, tax_values, value_key="value")
    answers = []
    for index, (label, recorded) in enumerate(zip(questions, raw["questions"], strict=True)):
        expected = {"status": label["status"], "value": label["answer"], "evidence": label["evidence"]}
        target = QUESTION_FIELDS.get(label["question"])
        answers.append({"index": index, **score_item(expected, recorded["response"], target, tax_values, value_key="answer")})
    return {"id": row["id"], "split": row["split"], "fields": fields, "questions": answers}


def scene_metrics(results):
    events = [item for _, item in results]
    positive = [item for item in events if item["expected_status"] == "ok"]
    with_refs = [item for item in events if item["required_evidence"]]
    without_refs = [item for item in events if not item["required_evidence"] and item["evidence_correct"][EVIDENCE_V1] is not None]
    jointly_scored = [item for item in positive if item["required_evidence"]]
    tax = [(sample, item["tax_as_total"]) for sample, item in results if item["tax_as_total"] is not None]
    flagged = [sample for sample, matched in tax if matched]
    return {
        "status_and_value": metric(item["status_and_value_correct"] for item in events),
        "answerable_value": metric(item["status_and_value_correct"] for item in positive),
        "refusal_by_status": {
            status: metric(item["status_and_value_correct"] for item in events if item["expected_status"] == status)
            for status in ("missing", "conflict", "unsupported")
        },
        "evidence": {scorer: {
            "required_evidence": metric(item["evidence_correct"][scorer] for item in with_refs),
            "empty_evidence": metric(item["evidence_correct"][scorer] for item in without_refs),
            "value_and_evidence": metric(item["status_and_value_correct"] and item["evidence_correct"][scorer]
                                         for item in jointly_scored),
        } for scorer in SCORERS},
        "tax_as_total": {"cases": len(flagged), "eligible": len(tax), "sample_ids": flagged},
    }


def aggregate(rows):
    fields = [(row["id"], item) for row in rows for item in row["fields"].values()]
    questions = [(row["id"], item) for row in rows for item in row["questions"]]
    return {"fields": scene_metrics(fields), "questions": scene_metrics(questions)}


def verify_snapshot_source(raw):
    upload = raw["upload"]
    reads = (raw["fields"], *(item["response"] for item in raw["questions"]))
    successful = [reply["body"] for reply in reads if reply and reply["ok"]]
    if not upload["ok"] and not successful:
        return
    keys = ("document_id", "ocr_version")
    if not upload["ok"] or not raw.get("ocr_snapshot") or any(
        reply[key] != upload["body"][key] for reply in successful for key in keys
    ):
        raise ValueError(f"Recorded responses do not share the uploaded OCR snapshot: {raw['id']}")


def rescore_run(source, output, audit, groups, split):
    source = Path(source)
    version_path = source / "versions.json"
    results_path = source / "samples.jsonl"
    versions = json.loads(version_path.read_text(encoding="utf-8"))
    expected_version = (audit["dataset_version"], audit["manifest_sha256"], split)
    if (versions["dataset_version"], versions["manifest_sha256"], versions["split"]) != expected_version:
        raise ValueError("Recorded run does not match the selected dataset, manifest hashes and split")

    selected = {row["id"]: row for name, rows in groups.items() if split in (name, "all") for row in rows}
    scored = []
    for line in results_path.read_text(encoding="utf-8").splitlines():
        raw = json.loads(line)
        row = selected.pop(raw["id"], None)
        if row is None or (raw["split"], raw["sha256"]) != (row["split"], row["sha256"]):
            raise ValueError(f"Recorded response has an unexpected sample, split or image hash: {raw['id']}")
        if [item["expected"] for item in raw["questions"]] != row["questions"] or raw["expected_fields"] != row["fields"]:
            raise ValueError(f"Recorded response labels differ from the audited source: {raw['id']}")
        verify_snapshot_source(raw)
        scored.append(score_sample(row, raw))
    if selected:
        raise ValueError(f"Recorded run is missing {len(selected)} selected sample(s)")

    metrics = {"all": aggregate(scored)}
    for group in groups:
        if split in (group, "all"):
            metrics[group] = aggregate([row for row in scored if row["split"] == group])
    summary = {"scoring_version": SCORING_ID, "evidence_scorers": list(SCORERS), "dataset_version": versions["dataset_version"],
               "split": split, "manifest_sha256": audit["manifest_sha256"], "rules_versions": versions["rules_versions"],
               "input_sha256": {"samples.jsonl": sha256(results_path), "versions.json": sha256(version_path)},
               "scorer_source_sha256": {name: sha256(Path(__file__).with_name(name))
                                        for name in ("receipt_eval_dual.py", "receipt_eval_data.py")},
               "metrics": metrics}
    write_json(output / "dual-summary.json", summary)
    (output / "dual-samples.jsonl").write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in scored), encoding="utf-8"
    )
    print(f"Scored {len(scored)} recorded samples with {', '.join(SCORERS)}", flush=True)
