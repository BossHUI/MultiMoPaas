"""Rehearse a pinned rule-only promotion using archived OCR and local HTTP."""

import argparse
import json
import platform
from importlib.metadata import version as installed_version
from pathlib import Path

import psutil

from evaluate_receipts import DATA, MODELS, ROOT, call, evaluate_document, host, performance, server
from receipt_eval_cord import load_real_cord
from receipt_eval_data import EVIDENCE_V1, evidence_matches, load_audit, sha256, write_json
from receipt_eval_dual import SCORERS, SCORING_ID, aggregate, score_sample, verify_snapshot_source
from release_receipts import read_json, read_active, service_source_id, write_state
from multimopaas.ocr import OCRSnapshot
from multimopaas.store import Document, Store

POLICY = ROOT / "artifacts/real-receipt-release/policy.json"
REAL_ARCHIVE = ROOT / ".service-data/real-receipt-expansion/baseline"
HISTORICAL_ARCHIVE = ROOT / "artifacts/phase5/evaluation"


def load_suite(name, folder, audit, groups, policy, split):
    expected = policy["archives"][name]
    if {key: sha256(folder / key) for key in expected} != expected:
        raise ValueError(f"Archive checksum differs from policy: {folder}")
    versions = read_json(folder / "versions.json")
    version_key = "real_dataset" if name == "real" else "historical_dataset"
    if (versions["dataset_version"], versions["manifest_sha256"], versions["rules_versions"], versions["split"]) != (
        policy[version_key], audit["manifest_sha256"], [policy["baseline"]], "all"
    ):
        raise ValueError(f"Archive version or manifest differs from policy: {folder}")
    archived = map(json.loads, (folder / "samples.jsonl").read_text(encoding="utf-8").splitlines())
    raw = {row["id"]: row for row in archived}
    rows = {}
    for group, items in groups.items():
        if split not in (group, "all"):
            continue
        for row in items:
            old = raw[row["id"]]
            if (old["split"], old["sha256"], old["expected_fields"], [q["expected"] for q in old["questions"]]) != (
                group, row["sha256"], row["fields"], row["questions"],
            ):
                raise ValueError(f"Archived row differs from locked gold for {row['id']}")
            verify_snapshot_source(old)
            rows[row["id"]] = (row, old)
    return {"rows": rows, "versions": versions}


def check_runtime(suites, policy):
    source_files = {f"multimopaas/{p.name}": sha256(p) for p in (ROOT / "multimopaas").glob("*.py")}
    archive = suites["real"]["versions"]
    before = archive["file_sha256"]
    changed = sorted(key for key in source_files.keys() | before.keys() if source_files.get(key) != before.get(key))
    score_hashes = {name: sha256(ROOT / "scripts" / name) for name in policy["scorer_source_sha256"]}
    if score_hashes != policy["scorer_source_sha256"] or policy["scoring_version"] != SCORING_ID:
        raise ValueError("Scoring source or version differs from policy")
    if changed != ["multimopaas/receipt.py"]:
        raise ValueError(f"Rule-only replay requires a single changed service file: {changed}")
    for suite in suites.values():
        if suite["versions"]["ocr_versions"] != archive["ocr_versions"]:
            raise ValueError("OCR versions differ between archived suites")
    for metadata in archive["ocr_versions"].values():
        if metadata["preprocessing"] != "original-image-v1":
            raise ValueError("Unexpected upload preprocessing for rule replay")
        runtime = metadata["runtime"]
        if runtime["python"] != platform.python_version() or any(
            runtime[name] != installed_version(name) for name in ("paddlepaddle", "paddleocr", "paddlex", "Pillow")
        ):
            raise ValueError("Local runtime differs from the archived OCR environment")
        for model, files in metadata["model_files_sha256"].items():
            for name, checksum in files.items():
                if sha256(MODELS / f"{model}_infer" / name) != checksum:
                    raise ValueError(f"Pinned OCR weight mismatch: {model}/{name}")
    return {"policy_sha256": sha256(POLICY), "service_source_id": service_source_id(ROOT),
            "archived_service_source_id": archive["service_source_id"], "changed_service_files": changed,
            "service_file_sha256": source_files, "scorer_source_sha256": score_hashes,
            "ocr_versions": archive["ocr_versions"], "manifest_sha256": archive["manifest_sha256"], "host": host()}


def seed_archive(database, suites):
    store = Store(database)
    store.initialize()
    for suite in suites.values():
        for row, old in suite["rows"].values():
            response = old["upload"]["body"]
            snapshot = OCRSnapshot.from_dict(old["ocr_snapshot"])
            document = Document(response["document_id"], response["ocr_version"], snapshot)
            source = dict(zip(("width", "height"), row["size"], strict=True), sha256=row["sha256"])
            store.save_document(document, response["request_id"], source,
                                suite["versions"]["ocr_versions"][response["ocr_version"]])


def create_feedback(client, record, policy):
    request = record["fields"]["body"]
    feedback = call(client, "POST", "/v1/feedback", json={
        "document_id": request["document_id"], "target_request_id": request["request_id"],
        "field": policy["field"], "correction": policy["expected_target_value"],
    })
    if not feedback["ok"] or feedback["status"] != 201:
        raise ValueError(f"Target feedback failed: {feedback['status']}")
    ticket = feedback["body"]
    if (ticket["target_request_id"], ticket["document_id"], ticket["version"], ticket["ocr_version"]) != (
        request["request_id"], request["document_id"], policy["baseline"], request["ocr_version"]
    ):
        raise ValueError("Feedback must refer to the baseline target request and original OCR version")
    return {**ticket, "field": policy["field"], "correction": policy["expected_target_value"],
            "sample_id": policy["development_target"], "http_status": feedback["status"]}


def run_rules(database, suites, version, output, policy, *, feedback=False):
    results, timings, missed = {}, {}, 0
    raw_reads = []
    with server(database, output / f"{version}-server.log", MODELS, rules_version=version) as (client, pid):
        process = psutil.Process(pid)
        peaks = [process.memory_info().peak_wset]
        ticket = None
        for name, suite in suites.items():
            fields, questions, scores = [], [], []
            for row, old in suite["rows"].values():
                record = evaluate_document(client, row, old["upload"])
                verify_snapshot_source({**record, "ocr_snapshot": old["ocr_snapshot"]})
                field_read, qa_reads = record["fields"], [item["response"] for item in record["questions"]]
                missed += sum(response["body"]["version"] != version
                              for response in (field_read, *qa_reads) if response and response["ok"])
                fields.append(field_read)
                questions.extend(qa_reads)
                scores.append(score_sample(row, record))
                raw_reads.append({"suite": name, **record})
                if feedback and row["id"] == policy["development_target"]:
                    ticket = create_feedback(client, record, policy)
                peaks.append(process.memory_info().peak_wset)
            results[name] = scores
            timings[name] = {"fields": performance(fields, len(fields)), "questions": performance(questions, len(questions))}
        health = client.get("/health").raise_for_status().json()
    (output / f"{version}-reads.jsonl").write_text(
        "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in raw_reads), encoding="utf-8"
    )
    return {"version": version, "scores": results, "timings": timings, "peak_working_set_bytes": max(peaks),
            "ocr_calls": health["ocr_predict_calls"], "wrong_http_version_count": missed, "ticket": ticket}


def compare_pairs(baseline, candidate, policy):
    pairs, changes, checks, p95, scores = {}, {}, {}, {}, {}
    for suite, before in baseline["scores"].items():
        after = candidate["scores"][suite]
        pairs[suite] = []
        changes[suite] = {"improved": [], "regressed": [], "new_wrong_values_or_tax": []}
        scores[suite] = {}
        for split in ("dev", "frozen"):
            if any(row["split"] == split for row in before):
                scores[suite][split] = {which: aggregate([row for row in rows if row["split"] == split])
                                        for which, rows in (("baseline", before), ("candidate", after))}
        for left, right in zip(before, after, strict=True):
            if (left["id"], left["split"]) != (right["id"], right["split"]):
                raise ValueError("Paired response IDs or splits differ")
            pairs[suite].append({"sample_id": left["id"], "split": left["split"], "baseline": left, "candidate": right})
            scenarios = {"fields": [(field, item, right["fields"][field]) for field, item in left["fields"].items()],
                         "questions": [(a["index"], a, b) for a, b in zip(left["questions"], right["questions"], strict=True)]}
            for scene, items in scenarios.items():
                for item_id, previous, current in items:
                    ref = {"id": left["id"], "split": left["split"], "scene": scene, "item": item_id}
                    metrics = {"status_and_value": (previous["status_and_value_correct"], current["status_and_value_correct"])}
                    for scorer in (SCORERS if suite == "real" else (EVIDENCE_V1,)):
                        metrics[f"evidence/{scorer}"] = (previous["evidence_correct"][scorer], current["evidence_correct"][scorer])
                    for name, (old, new) in metrics.items():
                        if old is not None and new is not None and old != new:
                            changes[suite]["improved" if new else "regressed"].append({**ref, "metric": name})
                    if (current["tax_as_total"] is True and previous["tax_as_total"] is not True) or (
                        current["target"] == policy["field"] and current["expected_status"] == "ok"
                        and current["actual_status"] == "ok" and not current["status_and_value_correct"]
                        and previous["actual_status"] != "ok"
                    ):
                        changes[suite]["new_wrong_values_or_tax"].append(ref)
        for endpoint, previous in baseline["timings"][suite].items():
            current = candidate["timings"][suite][endpoint]
            budget = policy["budgets"]
            old, new = previous["p95_ms"], current["p95_ms"]
            cap = min(budget["read_p95_max_ms"], old + budget["read_p95_max_increase_ms"]) if old is not None else None
            p95[f"{suite}/{endpoint}"] = {"baseline_ms": old, "candidate_ms": new, "ceiling_ms": cap,
                                          "passed": new is not None and cap is not None and new <= cap}
    target = next(pair for pair in pairs["real"] if pair["sample_id"] == policy["development_target"])
    for key, group in changes.items():
        for metric, items in (("no_regression", group["regressed"]), ("no_new_wrong_total", group["new_wrong_values_or_tax"])):
            checks[f"{key}_{metric}"] = not any(key == "historical" or item["split"] == "frozen" for item in items)
    checks["version_pair"] = (baseline["version"], candidate["version"]) == (policy["baseline"], policy["candidate"])
    checks["development_target_fixed"] = (
        not target["baseline"]["fields"][policy["field"]]["status_and_value_correct"]
        and target["candidate"]["fields"][policy["field"]]["status_and_value_correct"]
        and any(item["target"] == policy["field"] and item["status_and_value_correct"]
                for item in target["candidate"]["questions"])
    )
    budget = policy["budgets"]
    cap = min(budget["replay_peak_max_mib"] * 2**20,
              baseline["peak_working_set_bytes"] + budget["replay_peak_max_increase_mib"] * 2**20)
    checks["peak_working_set"] = candidate["peak_working_set_bytes"] <= cap
    checks["http_and_ocr"] = all(
        run["wrong_http_version_count"] == 0 and run["ocr_calls"] == budget["read_ocr_calls"]
        and all(item["errors"] == budget["read_http_errors"] and item["skipped"] == 0
                for suite in run["timings"].values() for item in suite.values()) for run in (baseline, candidate)
    )
    checks["read_p95"] = all(item["passed"] for item in p95.values())
    return {"passed": all(checks.values()), "checks": checks, "paired_scores": scores, "changes": changes,
            "read_p95": p95, "peak_working_set_bytes": {"baseline": baseline["peak_working_set_bytes"],
                                                         "candidate": candidate["peak_working_set_bytes"], "ceiling": cap}}, pairs


def active_read(database, state, output, label, pair, ticket, expected_rule, expected_value):
    with server(database, output / f"{label}-server.log", MODELS, release_file=state) as (client, _):
        path = f"/v1/documents/{ticket['document_id']}"
        fields = call(client, "GET", path + "/fields")
        answer = call(client, "POST", path + "/questions", json={"question": pair["questions"][0]["question"]})
        health = client.get("/health").raise_for_status().json()
        assert fields["status"] == answer["status"] == 200 and health["ocr_predict_calls"] == 0
        assert all(reply["body"]["version"] == expected_rule and reply["body"]["ocr_version"] == ticket["ocr_version"]
                   and reply["body"]["document_id"] == ticket["document_id"]
                   and reply["request_id"] == reply["body"]["request_id"] for reply in (fields, answer))
        field = fields["body"]["fields"][ticket["field"]]
        assert (field["status"], field["value"]) == (answer["body"]["status"], answer["body"]["answer"]) == expected_value
        assert field["evidence"] == answer["body"]["evidence"]
        return {"http_status": [fields["status"], answer["status"]], "version": expected_rule,
                "document_id": ticket["document_id"], "ocr_version": ticket["ocr_version"],
                "request_ids": [fields["request_id"], answer["request_id"]], "ocr_calls": health["ocr_predict_calls"],
                "result": {"status": field["status"], "value": field["value"]}, "evidence": field["evidence"]}


def promote(state, decision, version, source_id):
    before = read_active(state)
    if decision["passed"]:
        write_state(state, {"rules_version": version, "action": "promote", "service_source_id": source_id})
    return {**decision, "active_before": before, "active_after": read_active(state)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("dev", "rehearse"))
    parser.add_argument("--output", type=Path, required=True, help="Isolated replay data under .service-data")
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    output, artifacts = args.output.resolve(), args.artifacts.resolve()
    if not output.is_relative_to((ROOT / ".service-data").resolve()):
        parser.error("Keep replay databases under .service-data")
    output.mkdir(parents=True, exist_ok=False)
    artifacts.mkdir(parents=True, exist_ok=True)
    policy = read_json(POLICY)
    split = "dev" if args.phase == "dev" else "all"
    real_audit, real_groups = load_real_cord(DATA, output / "real-audit.json", "v2")
    suites = {"real": load_suite("real", REAL_ARCHIVE, real_audit, real_groups, policy, split)}
    if split == "all":
        audit, groups = load_audit(ROOT, DATA, output / "historical-audit.json")
        suites["historical"] = load_suite("historical", HISTORICAL_ARCHIVE, audit, groups, policy, "all")
    provenance = check_runtime(suites, policy)
    if split == "all":
        previous = read_json(artifacts / "development.json")
        if previous["provenance"] != provenance or not previous["checks"]["development_target_fixed"]:
            raise ValueError("Run development with this candidate source before frozen rehearsal")
    database = output / "snapshots.sqlite3"
    seed_archive(database, suites)
    baseline = run_rules(database, suites, policy["baseline"], output, policy, feedback=True)
    candidate = run_rules(database, suites, policy["candidate"], output, policy)
    decision, pairs = compare_pairs(baseline, candidate, policy)
    target, old = suites["real"]["rows"][policy["development_target"]]
    gold = target["fields"][policy["field"]]["value"]
    if gold != policy["expected_target_value"]:
        raise ValueError("Target differs from the preflight value")
    ticket = baseline["ticket"]
    decision.update(provenance=provenance, feedback_id=ticket["feedback_id"], profile=policy["profile_id"],
                    rule_versions={"baseline": baseline["version"], "candidate": candidate["version"]},
                    measured_http={"baseline": baseline["timings"], "candidate": candidate["timings"]})
    if split == "dev":
        write_json(artifacts / "development.json", decision)
        write_json(artifacts / "development-feedback.json", ticket)
        print(f"Development target fixed: {decision['checks']['development_target_fixed']}", flush=True)
        return 0 if decision["checks"]["development_target_fixed"] else 1

    write_json(artifacts / "pairs.json", pairs)
    state = output / "release.json"
    write_state(state, {"rules_version": policy["baseline"], "action": "rehearsal"})
    original = old["fields"]["body"]["fields"][policy["field"]]
    before = original["status"], original["value"]
    trace = {"before": active_read(database, state, output, "before", target, ticket, policy["baseline"], before)}
    negative, _ = compare_pairs(baseline, baseline, policy)
    old_state = sha256(state)
    blocked = promote(state, negative, policy["baseline"], provenance["service_source_id"])
    assert not blocked["passed"] and not blocked["checks"]["development_target_fixed"] and sha256(state) == old_state
    write_json(artifacts / "blocked.json", {k: blocked[k] for k in ("passed", "checks", "active_before", "active_after")})
    trace["after_block"] = active_read(database, state, output, "after-block", target, ticket, policy["baseline"], before)
    try:
        published = promote(state, decision, policy["candidate"], provenance["service_source_id"])
        write_json(artifacts / "decision.json", published)
        if published["passed"]:
            trace["candidate"] = active_read(database, state, output, "candidate", target, ticket, policy["candidate"], ("ok", gold))
            expected = target["questions"][0]["evidence"]
            actual = trace["candidate"]["evidence"]
            write_json(artifacts / "target-evidence.json", {
                "sample_id": target["id"], "expected": expected, "value": gold, "actual": actual,
                "evidence_score": {scorer: evidence_matches(expected, actual, scorer) for scorer in SCORERS},
                "feedback_id": ticket["feedback_id"],
            })
        else:
            assert sha256(state) == old_state
            trace["after_rejection"] = active_read(database, state, output, "after-rejection", target, ticket, policy["baseline"], before)
    finally:
        write_state(state, {"rules_version": policy["baseline"], "action": "rollback"})
        trace["after_rollback"] = active_read(database, state, output, "after-rollback", target, ticket, policy["baseline"], before)
        write_json(artifacts / "http-rehearsal.json", trace)
        write_json(artifacts / "feedback.json", ticket)
    print(f"Real rule promotion {'passed' if decision['passed'] else 'blocked'}; rollback verified over HTTP", flush=True)
    return 0 if decision["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
