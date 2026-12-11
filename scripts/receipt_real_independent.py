"""Verify a locked real-receipt holdout with one CPU OCR per image."""

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from dataclasses import asdict
from functools import partial
from pathlib import Path

from evaluate_receipts import DATA, MODELS, ROOT, call, evaluate_document, server
from prepare_cord_receipts import controlled_image, read_json
from receipt_amount_evidence import SCORER_ID, amount_evidence_matches
from receipt_eval_cord import manifest_hash
from receipt_eval_data import compare_splits, image_hashes, metric, sha256, validate_annotation, write_json
from receipt_eval_dual import EVIDENCE_V1, EVIDENCE_V2, score_sample, verify_snapshot_source

sys.path.insert(0, str(ROOT))
from multimopaas.ocr import OCRSnapshot
from multimopaas.receipt import IDR_TOTAL_RULES, answer_question, extract_fields, split_idr_totals
from multimopaas.release_state import service_source_id

MANIFEST = DATA / "real-independent-v1.json"
LOCK = DATA / "real-independent-lock-v1.json"
REFERENCE = IDR_TOTAL_RULES
OPTIONS = {"allow_comma_groups": True, "max_gap_heights": 20}
TOTAL = "total_including_tax"


def validate_images(rows):
    seen = set()
    for row in rows:
        if row["id"] in seen:
            raise ValueError(f"Duplicate receipt ID: {row['id']}")
        seen.add(row["id"])
        validate_annotation(row, partial=True)
        path = controlled_image(row["image"])
        pixel, dhash = image_hashes(path, row["size"])
        if (sha256(path), pixel, dhash) != (row["sha256"], row["pixel_sha256"], row["dhash"]):
            raise ValueError(f"Image integrity check failed: {row['id']}")


def load_frozen(output):
    data = read_json(MANIFEST)
    lock = read_json(LOCK)
    check = {"manifest_sha256": manifest_hash(MANIFEST), "baseline_rules": REFERENCE, "candidate_options": OPTIONS,
             "scorer_id": SCORER_ID, "scorer_sha256": manifest_hash(Path(__file__).with_name("receipt_amount_evidence.py")),
             "receipt_rule_sha256": manifest_hash(ROOT / "multimopaas/receipt.py"),
             "ocr_adapter_sha256": manifest_hash(ROOT / "multimopaas/paddle_backend.py")}
    if any(lock.get(key) != value for key, value in check.items()):
        raise ValueError("Freeze lock does not match the data, candidate or evidence scorer")
    frozen = data["frozen"]
    if len(frozen) < 8 or any(row["fields"].get(TOTAL, {}).get("status") != "ok" for row in frozen):
        raise ValueError("The independent test requires at least eight annotated inclusive totals")
    validate_images(frozen + data["coverage"])
    prior_path = DATA / "real-cord-pool-v2.json"
    prior = read_json(prior_path)["samples"]
    old = [{**row, "dhash": int(row["dhash64"], 16)} for row in prior]
    audit = compare_splits({"prior": old, "frozen": frozen}, "prior", "frozen")
    audit.update(prior_pool_sha256=manifest_hash(prior_path), frozen_size=len(frozen), locked=check)
    write_json(output / "overlap-audit.json", audit)
    if any(audit["cross_split_overlap"].values()) or audit["dhash_cross_split_flags"]:
        raise ValueError("Independent receipts overlap with previously observed originals or templates")
    return data


def snapshot_for(database, document_id):
    with closing(sqlite3.connect(database)) as connection:
        stored, runtime = connection.execute("SELECT snapshot, runtime FROM documents WHERE id = ?", (document_id,)).fetchone()
    return json.loads(stored), json.loads(runtime)


def candidate_result(row, snapshot, upload):
    fields = extract_fields(OCRSnapshot.from_dict(snapshot), rules_version=REFERENCE,
                            idr_candidates=partial(split_idr_totals, **OPTIONS))
    return {"upload": upload, "fields": {"ok": True, "body": {"fields": {key: asdict(value) for key, value in fields.items()}}},
            "questions": [{"response": {"ok": True, "body": asdict(answer_question(question["question"], fields))}}
                          for question in row["questions"]]}


def paired_scene(row, reply):
    scored = score_sample(row, reply)
    # The amount question is first in this holdout; the second is outside the supported scope.
    field = reply["fields"]["body"]["fields"][TOTAL]
    answer = reply["questions"][0]["response"]["body"]
    output = {"unsupported_refusal": scored["questions"][1]["status_and_value_correct"]}
    for name, result, outcome, value_key in (("fields", field, scored["fields"][TOTAL], "value"),
                                             ("questions", answer, scored["questions"][0], "answer")):
        is_match = amount_evidence_matches(row["amount_reference"], result["evidence"])
        evidence = {**outcome["evidence_correct"], SCORER_ID: is_match}
        output[name] = {"status": result["status"], "value": result[value_key], "citations": result["evidence"],
                        "value_correct": outcome["status_and_value_correct"], "evidence_correct": evidence,
                        "tax_as_total": outcome["tax_as_total"],
                        "joint_correct": {scorer: passed and outcome["status_and_value_correct"] for scorer, passed in evidence.items()}}
    return output


def group_scores(pairs, side):
    scores = {}
    for name in ("fields", "questions"):
        events = [pair[side][name] for pair in pairs]
        scores[name] = {"value_correct": metric(item["value_correct"] for item in events),
                        **{key: {scorer: metric(item[key][scorer] for item in events)
                                  for scorer in (EVIDENCE_V1, EVIDENCE_V2, SCORER_ID)}
                           for key in ("evidence_correct", "joint_correct")},
                        "tax_as_total": metric(item["tax_as_total"] for item in events if item["tax_as_total"] is not None)}
    scores["unsupported_refusal"] = metric(pair[side]["unsupported_refusal"] for pair in pairs)
    return scores


def run_frozen(rows, local, output):
    database = local / "receipts.sqlite3"
    pairs, runtimes, failures = [], {}, []
    with (local / "http-and-snapshots.jsonl").open("w", encoding="utf-8") as log, server(
        database, local / "server.log", MODELS, rules_version=REFERENCE
    ) as (client, _):
        for row in rows:
            path = controlled_image(row["image"])
            uploaded = call(client, "POST", "/v1/documents", files={"file": (path.name, path.read_bytes(), "application/octet-stream")})
            raw = evaluate_document(client, row, uploaded, evidence_scoring=EVIDENCE_V2)
            if not uploaded["ok"] or not raw["fields"]["ok"] or any(not q["response"]["ok"] for q in raw["questions"]):
                failures.append(row["id"])
                log.write(json.dumps(raw, ensure_ascii=False) + "\n")
                continue
            info = uploaded["body"]
            snapshot, runtime = snapshot_for(database, info["document_id"])
            raw["ocr_snapshot"] = snapshot
            verify_snapshot_source(raw)
            log.write(json.dumps(raw, ensure_ascii=False) + "\n")
            runtimes[info["ocr_version"]] = runtime
            candidate = candidate_result(row, snapshot, uploaded)
            pairs.append({"id": row["id"], "gold": row["fields"][TOTAL]["value"], "image_sha256": row["sha256"],
                          "baseline": paired_scene(row, raw), "candidate": paired_scene(row, candidate)})
            print(f"{row['id']}: {pairs[-1]['baseline']['fields']['value']} -> {pairs[-1]['candidate']['fields']['value']}", flush=True)
        calls = client.get("/health").raise_for_status().json()["ocr_predict_calls"]
    metrics = {name: group_scores(pairs, name) for name in ("baseline", "candidate")}
    checks = {"all_uploads_and_reads_succeeded": not failures and len(rows) == len(pairs), "one_ocr_per_image": calls == len(rows)}
    for scene in ("fields", "questions"):
        left, right = (metrics[side][scene] for side in ("baseline", "candidate"))
        checks[f"{scene}_value_gain"] = right["value_correct"]["correct"] > left["value_correct"]["correct"]
        checks[f"{scene}_joint_gain"] = right["joint_correct"][SCORER_ID]["correct"] > left["joint_correct"][SCORER_ID]["correct"]
        checks[f"{scene}_no_regression"] = all(
            (not p["baseline"][scene]["value_correct"] or p["candidate"][scene]["value_correct"])
            and (not p["baseline"][scene]["joint_correct"][SCORER_ID] or p["candidate"][scene]["joint_correct"][SCORER_ID])
            and (not p["candidate"][scene]["tax_as_total"] or p["baseline"][scene]["tax_as_total"])
            for p in pairs)
    checks["refusals_preserved"] = all(not pair["baseline"]["unsupported_refusal"] or pair["candidate"]["unsupported_refusal"]
                                       for pair in pairs)
    write_json(output / "paired.json", {"passed": all(checks.values()), "checks": checks, "metrics": metrics,
                                       "failures": failures, "ocr_calls": calls, "runtimes": runtimes,
                                       "service_source_id": service_source_id(ROOT), "pairs": pairs})
    return all(checks.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--local-output", type=Path)
    parser.add_argument("--audit-only", action="store_true")
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    data = load_frozen(output)
    if args.audit_only:
        return 0
    local = args.local_output.resolve() if args.local_output else ROOT
    if not local.is_relative_to((ROOT / ".service-data").resolve()):
        parser.error("Run with a new --local-output directory under .service-data")
    local.mkdir(parents=True, exist_ok=False)
    return 0 if run_frozen(data["frozen"], local, output) else 1


if __name__ == "__main__":
    raise SystemExit(main())
