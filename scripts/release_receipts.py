"""Compare paired receipt evaluations and manage the local active rule."""

import argparse
import json
import os
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

from evaluate_receipts import ROOT, quality, performance
from receipt_eval_data import EVIDENCE_V1, FIELDS, evidence_matches, sha256, write_json

sys.path.insert(0, str(ROOT))
from multimopaas.receipt import BASELINE_RULES, CANDIDATE_RULES
from multimopaas.release_state import DEFAULT_STATE, read_active, service_source_id

ENDPOINTS = ("预热后上传", "字段读取", "问答读取")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def body(request):
    return request["body"] if request and request["ok"] else {}


def extract_value(actual, answer_key):
    return {key: actual.get(key) for key in ("status", answer_key, "evidence")}


def score_row(row):
    actual = body(row["fields"]).get("fields", {})
    for name, expected in row["expected_fields"].items():
        prediction = actual.get(name, {})
        correct = expected["status"] == prediction.get("status") and expected["value"] == prediction.get("value")
        if correct != row["field_correct"][name]:
            raise ValueError(f"Invalid field score for {row['id']} / {name}")
    if row["document_pass"] != all(row["field_correct"].values()):
        raise ValueError(f"Invalid document score for {row['id']}")
    for qa in row["questions"]:
        expected = qa["expected"]
        prediction = body(qa["response"])
        correct = expected["status"] == prediction.get("status") and expected["answer"] == prediction.get("answer")
        evidence = bool(prediction) and evidence_matches(expected["evidence"], prediction["evidence"])
        if correct != qa["correct"] or evidence != qa["evidence_correct"]:
            raise ValueError(f"Invalid question or evidence score for {row['id']}")


def load_evaluation(folder):
    version = read_json(folder / "versions.json")
    summary = read_json(folder / "summary.json")
    manifest_paths = {split: ROOT / f"samples/receipt-eval/{split}.json" for split in ("dev", "frozen")}
    hashes = {split: sha256(path) for split, path in manifest_paths.items()}
    if version["split"] != "all" or version["manifest_sha256"] != hashes:
        raise ValueError(f"Use a full evaluation on both pinned manifests: {folder}")
    if version.get("evidence_scoring", EVIDENCE_V1) != EVIDENCE_V1:
        raise ValueError(f"The stage 4 release gate uses {EVIDENCE_V1}: {folder}")
    annotations = [(split, sample) for split, path in manifest_paths.items() for sample in read_json(path)["samples"]]
    rows = [json.loads(line) for line in (folder / "samples.jsonl").read_text(encoding="utf-8").splitlines()]
    if len(rows) != len(annotations):
        raise ValueError(f"Incomplete evaluation: {folder}")
    for row, (split, sample) in zip(rows, annotations, strict=True):
        if (row["split"], row["id"], row["sha256"], row["expected_fields"], [q["expected"] for q in row["questions"]]) != (
            split, sample["id"], sample["sha256"], sample["fields"], sample["questions"],
        ):
            raise ValueError(f"Evaluation differs from pinned annotations at {row['id']}")
        score_row(row)
    raw_quality = {
        "all": quality(rows),
        **{split: quality([row for row in rows if row["split"] == split]) for split in manifest_paths},
    }
    questions = [item["response"] for row in rows for item in row["questions"]]
    raw_performance = dict(zip(ENDPOINTS, (
        performance([row["upload"] for row in rows], len(rows)),
        performance([row["fields"] for row in rows], len(rows)),
        performance(questions, len(questions)),
    ), strict=True))
    if (raw_quality, raw_performance) != (summary["quality"], summary["performance"]["endpoints"]):
        raise ValueError(f"Evaluation summary differs from the measured requests: {folder}")
    return version, summary, rows


def pair_rows(baseline, candidate):
    pairs = []
    for left, right in zip(baseline, candidate, strict=True):
        fields = []
        for field in FIELDS:
            fields.append({
                "field": field, "expected": left["expected_fields"][field],
                "baseline_correct": left["field_correct"][field], "candidate_correct": right["field_correct"][field],
                "baseline": extract_value(body(left["fields"]).get("fields", {}).get(field, {}), "value"),
                "candidate": extract_value(body(right["fields"]).get("fields", {}).get(field, {}), "value"),
            })
        questions = []
        for before, after in zip(left["questions"], right["questions"], strict=True):
            questions.append({
                "expected": before["expected"],
                "baseline_correct": before["correct"], "candidate_correct": after["correct"],
                "baseline_evidence_correct": before["evidence_correct"],
                "candidate_evidence_correct": after["evidence_correct"],
                "baseline": extract_value(body(before["response"]), "answer"),
                "candidate": extract_value(body(after["response"]), "answer"),
            })
        before_ocr = left.get("ocr_snapshot", {}).get("lines")
        after_ocr = right.get("ocr_snapshot", {}).get("lines")
        pairs.append({
            "sample_id": left["id"], "split": left["split"], "image_sha256": left["sha256"],
            "baseline_document_pass": left["document_pass"], "candidate_document_pass": right["document_pass"],
            "ocr_lines_equal": before_ocr == after_ocr,
            "fields": fields, "questions": questions,
        })
    return pairs


def changes(pairs, measurements):
    improved, regressed = set(), set()
    for pair in pairs:
        for before, after in measurements(pair):
            if before and not after:
                regressed.add(pair["sample_id"])
            if after and not before:
                improved.add(pair["sample_id"])
    return {"improved_samples": sorted(improved), "regressed_samples": sorted(regressed)}


def comparisons(pairs):
    return {
        "fields": changes(pairs, lambda row: [(f["baseline_correct"], f["candidate_correct"]) for f in row["fields"]]),
        "documents": changes(pairs, lambda row: [(row["baseline_document_pass"], row["candidate_document_pass"])]),
        "answers_and_refusals": changes(pairs, lambda row: [
            (q["baseline_correct"], q["candidate_correct"]) for q in row["questions"]
        ]),
        "required_evidence": changes(pairs, lambda row: [
            (q["baseline_evidence_correct"], q["candidate_evidence_correct"])
            for q in row["questions"] if q["expected"]["evidence"]
        ]),
    }


def compare(baseline, candidate, ticket):
    base_version, base_scores, base_rows = load_evaluation(baseline)
    cand_version, cand_scores, cand_rows = load_evaluation(candidate)
    base_perf, cand_perf = base_scores["performance"], cand_scores["performance"]
    pairs = pair_rows(base_rows, cand_rows)
    dev = [pair for pair in pairs if pair["split"] == "dev"]
    frozen = comparisons([pair for pair in pairs if pair["split"] == "frozen"])
    target = next(row for row in dev if row["sample_id"] == ticket["sample_id"])
    target_field = next(item for item in target["fields"] if item["field"] == ticket["field"])
    target_question = next(item for item in target["questions"] if item["expected"] == ticket["question"])
    feedback = ticket["feedback"]
    expected_fix = (
        feedback["target_request_id"] == ticket["original_response"]["request_id"]
        and feedback["document_id"] == ticket["upload"]["document_id"]
        and feedback["version"] == BASELINE_RULES
        and feedback["ocr_version"] in base_version["ocr_versions"]
        and target["image_sha256"] == ticket["sha256"]
        and target_field["expected"] == ticket["expected"]
        and not target_field["baseline_correct"] and target_field["candidate_correct"]
        and not target_question["baseline_correct"] and target_question["candidate_correct"]
    )
    timings = {}
    for endpoint, absolute, factor, allowance in (
        (ENDPOINTS[0], 15_000, 1.20, 0), (ENDPOINTS[1], 250, 1, 50), (ENDPOINTS[2], 250, 1, 50),
    ):
        before = base_perf["endpoints"][endpoint]["p95_ms"]
        after = cand_perf["endpoints"][endpoint]["p95_ms"]
        ceiling = min(absolute, factor * before + allowance) if before is not None else None
        timings[endpoint] = {"baseline_p95_ms": before, "candidate_p95_ms": after, "ceiling_ms": ceiling,
                             "passed": after is not None and ceiling is not None and after <= ceiling}
    memory = {
        "baseline_bytes": base_perf["peak_rss_bytes"], "candidate_bytes": cand_perf["peak_rss_bytes"],
        "ceiling_bytes": min(2 * 1024**3, base_perf["peak_rss_bytes"] + 128 * 1024**2),
    }
    checks = {
        "same_profile": all(base_version[key] == cand_version[key] for key in (
            "dataset_version", "profile_id", "manifest_sha256", "python", "installed_distributions",
            "cold_warmup_image_sha256", "ocr_versions",
        )) and all(base_perf[key] == cand_perf[key] for key in (
            "host", "concurrency", "input_sizes", "peak_rss_method",
        )),
        "rule_versions": (base_version["rules_versions"], cand_version["rules_versions"]) == (
            [BASELINE_RULES], [CANDIDATE_RULES],
        ),
        "candidate_source_matches_workspace": cand_version["service_source_id"] == service_source_id(ROOT),
        "development_feedback_case_fixed": expected_fix,
        "frozen_fields_held": not frozen["fields"]["regressed_samples"],
        "frozen_answers_and_refusals_held": not frozen["answers_and_refusals"]["regressed_samples"],
        "frozen_required_evidence_held": not frozen["required_evidence"]["regressed_samples"],
        "upload_p95": timings[ENDPOINTS[0]]["passed"],
        "fields_p95": timings[ENDPOINTS[1]]["passed"],
        "qa_p95": timings[ENDPOINTS[2]]["passed"],
        "peak_rss": memory["candidate_bytes"] <= memory["ceiling_bytes"],
        "no_http_errors_or_skips": all(
            endpoint["errors"] == 0 and endpoint["skipped"] == 0
            for perf in (base_perf, cand_perf) for endpoint in perf["endpoints"].values()
        ),
    }
    return {
        "passed": all(checks.values()), "checks": checks, "feedback_id": feedback["feedback_id"],
        "target_sample": target["sample_id"],
        "rules_versions": {"baseline": base_version["rules_versions"], "candidate": cand_version["rules_versions"]},
        "service_source_ids": {"baseline": base_version["service_source_id"], "candidate": cand_version["service_source_id"]},
        "quality": {"baseline": base_scores["quality"], "candidate": cand_scores["quality"]},
        "changes": {"all": comparisons(pairs), "dev": comparisons(dev), "frozen": frozen},
        "p95": timings, "peak_rss": memory,
        "http": {"baseline": base_perf["endpoints"], "candidate": cand_perf["endpoints"]},
        "pairs": pairs,
    }


def write_state(path, active):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as pending:
        pending.write(json.dumps(active, indent=2) + "\n")
    tmp_path = Path(pending.name)
    try:
        os.replace(tmp_path, path)
    finally:
        tmp_path.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "promote", "rollback"))
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--feedback", type=Path, default=ROOT / "artifacts/phase4/target-feedback.json")
    parser.add_argument("--state", type=Path, default=ROOT / DEFAULT_STATE)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    before = read_active(args.state)
    if args.action == "rollback":
        write_state(args.state, {"rules_version": BASELINE_RULES, "action": "rollback"})
        write_json(args.output, {"action": "rollback", "active_before": before, "active_after": read_active(args.state)})
        return 0
    if not args.baseline or not args.candidate:
        parser.error("--baseline and --candidate are required for check and promote")
    try:
        decision = compare(args.baseline, args.candidate, read_json(args.feedback))
    except (OSError, KeyError, TypeError, ValueError) as error:
        decision = {"passed": False, "checks": {"valid_evaluation": False}, "error": str(error)}
    if decision["passed"] and args.action == "promote":
        write_state(args.state, {"rules_version": CANDIDATE_RULES, "action": "promote",
                                 "service_source_id": decision["service_source_ids"]["candidate"]})
    decision.update(action=args.action, active_before=before, active_after=read_active(args.state))
    write_json(args.output, decision)
    failed = [key for key, passed in decision["checks"].items() if not passed]
    print(f"{args.action}: {'passed' if decision['passed'] else 'blocked'}, active={decision['active_after']}, failed={failed}")
    return 0 if decision["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
