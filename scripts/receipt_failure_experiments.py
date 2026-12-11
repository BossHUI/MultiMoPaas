"""Run pinned, development-only ablations for receipt amounts."""

import argparse
import json
import re
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from dataclasses import asdict
from functools import partial
from pathlib import Path

import psutil

from evaluate_receipts import DATA, MODELS, ROOT, SAMPLE, call, evaluate_document, host, performance, server
from prepare_cord_receipts import controlled_image, parse_idr, read_json
from receipt_eval_cord import evaluation_row, manifest_hash
from receipt_eval_data import intersection_box, area, sha256, validate_annotation, write_json
from receipt_eval_dual import SCORING_ID, TOTAL, aggregate, score_sample, verify_snapshot_source

sys.path.insert(0, str(ROOT))
from multimopaas.ocr import OCRSnapshot
from multimopaas.receipt import IDR_TOTAL_RULES, answer_question, extract_fields, split_idr_totals
from multimopaas.release_state import service_source_id

TRIAGE = DATA / "cord-dev-triage-v1.json"
ARCHIVE = ROOT / ".service-data/real-receipt-expansion/baseline/samples.jsonl"
FEEDBACK = ROOT / "artifacts/real-receipt-release/feedback.json"


def load_development(policy):
    dev, pool = (DATA / f"real-cord-{part}-v2.json" for part in ("dev", "pool"))
    lock = read_json(DATA / "real-cord-lock-v2.json")
    if (policy["dataset_version"], policy["reference_rule"]) != (lock["dataset_version"], IDR_TOTAL_RULES):
        raise ValueError("Triage must refer to the pinned development data and rule version")
    if not manifest_hash(dev) == policy["development_manifest_sha256"] == lock["manifest_sha256"]["dev"] or (
        manifest_hash(pool) != lock["manifest_sha256"]["pool"] or sha256(ARCHIVE) != policy["snapshot_archive_sha256"]
    ):
        raise ValueError("The development data or OCR archive has changed")
    ids = read_json(dev)["sample_ids"]
    dev_ids = set(ids)
    upstream = {item["id"]: item for item in read_json(pool)["samples"] if item["id"] in dev_ids}
    rows = {sample_id: evaluation_row(upstream[sample_id], "dev") for sample_id in ids}
    archived = map(json.loads, ARCHIVE.read_text(encoding="utf-8").splitlines())
    saved_rows = [item for item in archived if item["split"] == "dev" and item["id"] in dev_ids]
    snapshots = {item["id"]: item for item in saved_rows}
    if len(rows) != len(ids) or len(saved_rows) != len(rows) or rows.keys() != snapshots.keys():
        raise ValueError("The OCR archive must include each development ID once")
    for sample_id, row in rows.items():
        saved = snapshots[sample_id]
        if (saved["sha256"], saved["expected_fields"], [item["expected"] for item in saved["questions"]]) != (
            row["sha256"], row["fields"], row["questions"],
        ) or sha256(controlled_image(row["image"])) != row["sha256"]:
            raise ValueError(f"OCR archive or original image differs from the manifest: {sample_id}")
        verify_snapshot_source(saved)
        validate_annotation(row, partial=True)
    if policy["cases"].keys() != {sample_id for sample_id, row in rows.items() if TOTAL in row["fields"]}:
        raise ValueError("Expected a diagnosis for each development receipt with a reference total")
    feedback = read_json(FEEDBACK)
    annotated = rows[policy["feedback_sample"]]
    original_upload = snapshots[annotated["id"]]["upload"]["body"]
    if (feedback["feedback_id"], feedback["sample_id"], feedback["correction"], feedback["document_id"],
            feedback["field"], feedback["ocr_version"]) != (
        policy["feedback_id"], annotated["id"], annotated["fields"][TOTAL]["value"],
        original_upload["document_id"], TOTAL, original_upload["ocr_version"],
    ):
        raise ValueError("The triage feedback must match the original document and label")
    return rows, snapshots, feedback


def diagnosis(rows, snapshots, feedback, policy):
    cases = []
    for sample_id, review in policy["cases"].items():
        raw = snapshots[sample_id]["ocr_snapshot"]["lines"]
        cases.append({"id": sample_id, "cause": review["cause"], "note": review["note"],
                      "feedback_id": feedback["feedback_id"] if sample_id == feedback["sample_id"] else None,
                      "gold_total": rows[sample_id]["fields"][TOTAL]["value"],
                      "ocr_context": [{"line_index": index, "text": raw[index]["text"], "polygon": raw[index]["polygon"]}
                                      for index in review["snapshot_lines"]]})
    return {"reference_rule": policy["reference_rule"], "development_images": len(rows), "reviewed_amounts": len(cases),
            "unlabeled_amounts": len(rows) - len(cases), "cause_counts": dict(Counter(item["cause"] for item in cases)),
            "cases": cases}


def scores_for_rules(rows, snapshots, options):
    output = {}
    for sample_id, row in rows.items():
        snapshot = OCRSnapshot.from_dict(snapshots[sample_id]["ocr_snapshot"])
        fields = extract_fields(snapshot, rules_version=IDR_TOTAL_RULES, idr_candidates=partial(split_idr_totals, **options))
        answers = [asdict(answer_question(question["question"], fields)) for question in row["questions"]]
        raw = {"fields": {"ok": True, "body": {"fields": {key: asdict(value) for key, value in fields.items()}}},
               "questions": [{"response": {"ok": True, "body": item}} for item in answers]}
        output[sample_id] = {"scores": score_sample(row, raw), "total": asdict(fields[TOTAL]), "answers": answers}
    return output


def compact_result(item):
    def compact(body, key):
        return {"status": body["status"], "value": body[key], "ocr_line_indices": [ref["line_index"] for ref in body["evidence"]]}

    return {"total": compact(item["total"], "value"), "answers": [compact(body, "answer") for body in item["answers"]],
            "scores": item["scores"]}


def compare_rules(before, after, rows, snapshots, options_before, options_after):
    pairs, changed = [], []
    for sample_id, row in rows.items():
        left, right = compact_result(before[sample_id]), compact_result(after[sample_id])
        if left != right:
            changed.append(sample_id)
        pairs.append({"id": sample_id, "image_sha256": row["sha256"],
                      "ocr_version": snapshots[sample_id]["upload"]["body"]["ocr_version"],
                      "gold_total": row["fields"].get(TOTAL, {}).get("value"), "baseline": left, "candidate": right})
    return {"baseline_options": options_before, "candidate_options": options_after, "changed_sample_ids": changed,
            "scoring": {"baseline": aggregate([item["scores"] for item in before.values()]),
                        "candidate": aggregate([item["scores"] for item in after.values()])},
            "ocr_calls": 0, "pairs": pairs}


def rules_trial(rows, snapshots, policy):
    local = policy["experiments"]
    fixed_gap = local["group_separator"]["max_gap_heights"]
    wider_gap = local["column_gap"]["candidate"]
    if (local["column_gap"]["baseline"], local["column_gap"]["group_separator"]) != (fixed_gap, "dot-or-comma"):
        raise ValueError("The column test must keep the separator experiment's candidate options")
    plans = [{"allow_comma_groups": enable_comma, "max_gap_heights": gap}
             for enable_comma, gap in ((False, fixed_gap), (True, fixed_gap), (True, wider_gap))]
    results = [scores_for_rules(rows, snapshots, options) for options in plans]
    return {name: compare_rules(results[index], results[index + 1], rows, snapshots, plans[index], plans[index + 1])
            for index, name in enumerate(("group_separator", "column_gap"))}


def log_document(database, document_id):
    with closing(sqlite3.connect(database)) as connection:
        raw, runtime, source = connection.execute("SELECT snapshot, runtime, source FROM documents WHERE id = ?",
                                                   (document_id,)).fetchone()
    return json.loads(raw), json.loads(runtime), json.loads(source)


def region_amounts(row, snapshot):
    gold = row["fields"][TOTAL]["value"]
    ref = next(candidate for candidate in row["amount_candidates"] if candidate["kind"] == "printed_total"
               and candidate["bbox"] == row["questions"][0]["evidence"][0]["bbox"])
    xs, ys = zip(*(point for word in ref["words"] if word["role"] == "value" for point in word["quad"]))
    box = min(xs), min(ys), max(xs), max(ys)
    fragments = []
    for index, line in enumerate(snapshot["lines"]):
        x, y = zip(*line["polygon"])
        region = min(x), min(y), max(x), max(y)
        if area(intersection_box(box, region)) >= 0.40 * area(box):
            suffix = re.search(r"[+-]?[0-9][0-9.,]*$", line["text"].strip())
            fragments.append({"line_index": index, "text": line["text"], "bbox": region,
                              "matches_gold_amount": suffix is not None and parse_idr(suffix[0]) == gold})
    return {"gold_amount_box": box, "fragments": fragments,
            "has_gold_amount": any(item["matches_gold_amount"] for item in fragments)}


def scale_arm(factor, rows, repetitions, local, version):
    output = local / f"scale-{factor}x"
    output.mkdir()
    database = output / "eval.sqlite3"
    records, peaks, runtimes = [], [], {}
    with server(database, output / "server.log", MODELS, rules_version=version,
                app_module="scripts.ocr_experiment_app:app", extra_env={"MULTIMOPAAS_EXPERIMENT_SCALE": str(factor)}) as (client, pid):
        process = psutil.Process(pid)

        def upload_image(image):
            return call(client, "POST", "/v1/documents", files={"file": (image.name, image.read_bytes(), "image/png")})

        warm = [upload_image(SAMPLE), upload_image(SAMPLE)]
        write_json(output / "warmup.json", warm)
        if not all(item["ok"] for item in warm):
            raise RuntimeError(f"Model initialization or warmup failed: {output}")
        peaks.append(process.memory_info().peak_wset)
        for repeat in range(1, repetitions + 1):
            for row in rows:
                submitted = upload_image(controlled_image(row["image"]))
                raw = evaluate_document(client, row, submitted)
                snapshot, region = None, None
                if submitted["ok"]:
                    info = submitted["body"]
                    snapshot, runtime, source = log_document(database, info["document_id"])
                    if source["sha256"] != row["sha256"] or snapshot["image_size"] != row["size"]:
                        raise ValueError(f"Experiment changed the uploaded image or original pixel frame: {row['id']}")
                    runtimes[info["ocr_version"]] = runtime
                    region = region_amounts(row, snapshot)
                record = {**raw, "repeat": repeat, "ocr_snapshot": snapshot, "amount_region": region}
                verify_snapshot_source(record)
                records.append(record)
                peaks.append(process.memory_info().peak_wset)
        ocr_calls = client.get("/health").raise_for_status().json()["ocr_predict_calls"]
    (output / "samples.jsonl").write_text("".join(json.dumps(item, ensure_ascii=False) + "\n" for item in records), encoding="utf-8")
    timings = {"upload": performance((item["upload"] for item in records), len(records)),
               "fields": performance((item["fields"] for item in records), len(records)),
               "questions": performance((qa["response"] for item in records for qa in item["questions"]),
                                        sum(len(item["questions"]) for item in records))}
    return records, {"factor": factor, "windows_peak_working_set_bytes": max(peaks), "ocr_calls_including_warmup": ocr_calls,
                     "runtimes_by_ocr_version": runtimes, "timings": timings,
                     "warmup_upload_ms": [item["latency_ms"] for item in warm]}


def scale_trial(rows, policy, local):
    config = policy["experiments"]["image_scale"]
    if config["kernel"] != "LANCZOS" or (config["baseline"], config["candidate"]) != (1, 2):
        raise ValueError("The scale experiment is pinned to 1× and 2× LANCZOS")
    selected = [rows[sample_id] for sample_id in config["samples"]]
    completed = [scale_arm(config[key], selected, config["repetitions"], local, IDR_TOTAL_RULES)
                 for key in ("baseline", "candidate")]
    by_arm = {key: {"timing": timing, "scoring": aggregate([score_sample(rows[item["id"]], item) for item in records])}
              for key, (records, timing) in zip(("baseline", "candidate"), completed, strict=True)}
    runtime_without_scale = []
    for (_, timing), factor in zip(completed, (1, 2), strict=True):
        runtimes = timing["runtimes_by_ocr_version"]
        if len(runtimes) > 1:
            raise ValueError("The OCR version changed during a scale arm")
        for metadata in runtimes.values():
            runtime = dict(metadata["runtime"])
            if runtime.pop("experiment_scale") != factor:
                raise ValueError("Recorded scale differs from the requested factor")
            runtime_without_scale.append({**metadata, "runtime": runtime})
    if len(runtime_without_scale) == 2 and runtime_without_scale[0] != runtime_without_scale[1]:
        raise ValueError("Scale arms used different OCR settings other than the scale factor")
    pairs = []

    def outcome(item, factor):
        return {"ocr_input_size": [n * factor for n in item["size"]], "http_status": item["upload"]["status"],
                "upload_ms": item["upload"]["latency_ms"], "amount_region": item["amount_region"],
                "score": score_sample(rows[item["id"]], item)}

    for left, right in zip(completed[0][0], completed[1][0], strict=True):
        assert (left["id"], left["repeat"], left["sha256"]) == (right["id"], right["repeat"], right["sha256"])
        pairs.append({"id": left["id"], "image_sha256": left["sha256"], "repeat": left["repeat"],
                      "original_size": left["size"], "baseline": outcome(left, config["baseline"]),
                      "candidate": outcome(right, config["candidate"])})
    return {"host": host(), "concurrency": 1, "rules_version": IDR_TOTAL_RULES,
            "ocr_runtime_matched_except_scale": len(runtime_without_scale) == 2,
            "warmup": {"cold_uploads": 1, "warmup_uploads": 1, "image_sha256": sha256(SAMPLE)},
            "scale": config, "arms": by_arm, "paired_samples": pairs}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--local-output", type=Path)
    parser.add_argument("--only", choices=("rules", "scale"))
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    policy = read_json(TRIAGE)
    rows, snapshots, feedback = load_development(policy)
    version = {"dataset": policy["dataset_version"], "development_manifest_sha256": policy["development_manifest_sha256"],
               "snapshot_archive_sha256": policy["snapshot_archive_sha256"], "triage_sha256": sha256(TRIAGE),
               "feedback_id": feedback["feedback_id"], "service_source_id": service_source_id(ROOT),
               "scoring_version": SCORING_ID,
               "experiment_sources": {name: sha256(ROOT / "scripts" / name) for name in (
                   "receipt_failure_experiments.py", "ocr_experiment_app.py", "receipt_eval_dual.py", "receipt_eval_data.py")}}
    write_json(output / "versions.json", version)
    write_json(output / "diagnosis.json", diagnosis(rows, snapshots, feedback, policy))
    if args.only != "scale":
        results = rules_trial(rows, snapshots, policy)
        write_json(output / "rules.json", results)
        print(f"Compared {len(rows)} archived images with zero OCR calls", flush=True)
    if args.only != "rules":
        local = args.local_output.resolve() if args.local_output else ROOT
        if not local.is_relative_to((ROOT / ".service-data").resolve()):
            parser.error("Provide a new --local-output directory under .service-data for raw OCR")
        local.mkdir(parents=True, exist_ok=False)
        report = scale_trial(rows, policy, local)
        write_json(output / "scale.json", report)
        print(f"Measured {len(report['paired_samples'])} CPU upload pairs", flush=True)


if __name__ == "__main__":
    main()
