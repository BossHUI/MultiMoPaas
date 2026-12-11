"""Measure receipt quality and latency against a fresh local HTTP service."""

import argparse
import hashlib
import json
import math
import platform
import sqlite3
from collections import Counter
from contextlib import closing
from importlib.metadata import distributions
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from zipfile import ZIP_DEFLATED, ZipFile

import httpx
import psutil

from check_receipt_http import ROOT, SAMPLE, server
from receipt_eval_cord import VERSION_PREFIX as CORD_VERSION_PREFIX, load_real_cord
from receipt_eval_data import EVIDENCE_V1, EVIDENCE_V2, FIELDS, evidence_matches, load_audit, metric, sha256, write_json
from receipt_eval_dual import rescore_run

DATA = ROOT / "samples/receipt-eval"
MODELS = ROOT / ".ocr-models"
PROFILE_ID = "receipt-http-single-v1"


def call(client, method, path, **kwargs):
    start = perf_counter()
    try:
        response = client.request(method, path, **kwargs)
    except httpx.HTTPError as error:
        return {"ok": False, "status": None, "latency_ms": (perf_counter() - start) * 1000,
                "request_id": None, "body": None, "transport_error": type(error).__name__}
    elapsed = (perf_counter() - start) * 1000
    try:
        body = response.json()
    except ValueError:
        body = None
    return {"ok": response.is_success and isinstance(body, dict), "status": response.status_code,
            "latency_ms": elapsed, "request_id": response.headers.get("X-Request-ID"), "body": body}


def upload(client, path):
    return call(client, "POST", "/v1/documents", files={"file": (path.name, path.read_bytes(), "image/png")})


def evaluate_sample(client, row, evidence_scoring=EVIDENCE_V1):
    submitted = upload(client, ROOT / row["image"])
    return evaluate_document(client, row, submitted, evidence_scoring)


def evaluate_document(client, row, submitted, evidence_scoring=EVIDENCE_V1):
    extraction = None
    responses = []
    if submitted["ok"]:
        url = f"/v1/documents/{submitted['body']['document_id']}"
        extraction = call(client, "GET", f"{url}/fields")
        responses = [call(client, "POST", f"{url}/questions", json={"question": item["question"]})
                     for item in row["questions"]]
    extracted = extraction["body"]["fields"] if extraction and extraction["ok"] else {}
    field_correct = {
        field: field in extracted and actual["status"] == extracted[field]["status"]
        and actual["value"] == extracted[field]["value"]
        for field, actual in row["fields"].items()
    }
    questions = []
    for index, expected in enumerate(row["questions"]):
        got = responses[index] if index < len(responses) else None
        actual = got["body"] if got and got["ok"] else {}
        evidence = actual.get("evidence", [])
        result = {
            "expected": expected,
            "response": got,
            "correct": expected["status"] == actual.get("status") and expected["answer"] == actual.get("answer"),
            "evidence_correct": bool(actual) and evidence_matches(expected["evidence"], evidence, evidence_scoring),
        }
        if evidence_scoring == EVIDENCE_V2:
            result["evidence_correct_v1"] = bool(actual) and evidence_matches(expected["evidence"], evidence)
        questions.append(result)
    return {
        **{key: row[key] for key in ("id", "split", "image", "sha256", "size", "original_group",
                                     "template_group", "variant", "difficulty", "tags")},
        "expected_fields": row["fields"],
        "field_correct": field_correct,
        "document_pass": all(field_correct.values()) if field_correct else None,
        "upload": submitted,
        "fields": extraction,
        "questions": questions,
    }


def quality(rows):
    questions = [item for row in rows for item in row["questions"]]
    return {
        "fields": metric(correct for row in rows for correct in row["field_correct"].values()),
        **{field: metric(row["field_correct"][field] for row in rows if field in row["field_correct"]) for field in FIELDS},
        "all_fields_on_document": metric(row["document_pass"] for row in rows if row["document_pass"] is not None),
        "qa_answerable": metric(item["correct"] for item in questions if item["expected"]["status"] == "ok"),
        "qa_refusal": metric(item["correct"] for item in questions if item["expected"]["status"] != "ok"),
        "qa_evidence": metric(item["evidence_correct"] for item in questions if item["expected"]["evidence"]),
        "qa_empty_evidence": metric(item["evidence_correct"] for item in questions if not item["expected"]["evidence"]),
        "qa_refusal_by_status": {
            status: metric(item["correct"] for item in questions if item["expected"]["status"] == status)
            for status in ("missing", "conflict", "unsupported")
        },
    }


def evidence_comparison(rows):
    annotated = [item for row in rows for item in row["questions"] if item["expected"]["evidence"]]
    answerable = [item for item in annotated if item["expected"]["status"] == "ok"]
    return {
        scorer: {
            "required_evidence": metric(item[key] for item in annotated),
            "answer_and_evidence": metric(item["correct"] and item[key] for item in answerable),
        }
        for scorer, key in ((EVIDENCE_V1, "evidence_correct_v1"), (EVIDENCE_V2, "evidence_correct"))
    }


def performance(requests, planned):
    requests = [request for request in requests if request is not None]
    successful = sorted(request["latency_ms"] for request in requests if request["ok"])
    return {
        "planned": planned, "attempted": len(requests), "successful": len(successful),
        "errors": len(requests) - len(successful), "skipped": planned - len(requests),
        "p50_ms": successful[math.ceil(len(successful) * 0.50) - 1] if successful else None,
        "p95_ms": successful[math.ceil(len(successful) * 0.95) - 1] if successful else None,
        "serial_success_per_second": len(successful) * 1000 / sum(request["latency_ms"] for request in requests)
        if requests else None,
    }


def snapshot_source(project, output):
    paths = sorted((project / "multimopaas").glob("*.py"))
    if not (project / "multimopaas/api.py").is_file():
        raise ValueError(f"No receipt API in {project}")
    files = {path.relative_to(project).as_posix(): sha256(path) for path in paths}
    archive = output / "service-source.zip"
    with ZipFile(archive, "w", compression=ZIP_DEFLATED) as package:
        for path in paths:
            package.write(path, path.relative_to(project))
    return {
        "file_sha256": files,
        "service_source_id": "sha256:" + hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest(),
        "source_archive_sha256": sha256(archive),
    }


def host():
    cpu = platform.processor()
    if platform.system() == "Windows":
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            cpu = winreg.QueryValueEx(key, "ProcessorNameString")[0]
    return {"os": platform.platform(), "cpu": cpu, "logical_cpus": psutil.cpu_count(),
            "ram_bytes": psutil.virtual_memory().total}


def render_summary(path, summary):
    names = {
        "fields": "字段精确匹配", "date": "日期", "document_id": "单据编号",
        "total_including_tax": "含税合计", "all_fields_on_document": "整单通过",
        "qa_answerable": "有答案正确", "qa_refusal": "无唯一答案拒答",
        "qa_evidence": "应有证据的证据正确", "qa_empty_evidence": "应为空的证据正确",
    }
    if summary["dataset_version"].startswith(CORD_VERSION_PREFIX):
        names["all_fields_on_document"] = "已标注字段全对"
    headers = {"all": "合计", "dev": "开发", "frozen": "冻结", "amount": "金额错配验收"}
    columns = ["all", "dev", "frozen"] if "amount" not in summary["quality"] else ["amount"]
    lines = ["# 单据评测汇总", "", f"评测集 `{summary['dataset_version']}`，负载 `{PROFILE_ID}`，"
             f"证据评分 `{summary.get('evidence_scoring', EVIDENCE_V1)}`。", "",
             "| 指标 | " + " | ".join(headers[key] for key in columns) + " |",
             "| --- |" + " ---: |" * len(columns)]

    def count(row):
        return f"{row['correct']}/{row['total']}" if row["total"] else "—"

    for key, name in names.items():
        values = [count(summary["quality"][split][key]) if split in summary["quality"] else "—"
                  for split in columns]
        lines.append(f"| {name} | {' | '.join(values)} |")
    if "evidence_comparison" in summary:
        lines.extend(["", "| 证据评分 | 应有证据正确 | 有答案且证据正确 |", "| --- | ---: | ---: |"])
        for scorer, scores in summary["evidence_comparison"].items():
            lines.append(f"| {scorer} | {count(scores['required_evidence'])} | {count(scores['answer_and_evidence'])} |")
    lines.extend(["", "| HTTP 测量项 | 成功 / 已执行 | 错误 | P50 ms | P95 ms | 串行成功请求/s |",
                  "| --- | ---: | ---: | ---: | ---: | ---: |"])
    for name, item in summary["performance"]["endpoints"].items():
        times = [f"{v:.2f}" if v is not None else "—" for v in (
            item["p50_ms"], item["p95_ms"], item["serial_success_per_second"]
        )]
        lines.append(f"| {name} | {item['successful']}/{item['attempted']} | {item['errors']} | {' | '.join(times)} |")
    timings = summary["performance"]
    lines.extend([
        "",
        f"服务进程启动至健康检查通过耗时 {timings['cold_start_ready_ms']:.2f} ms，"
        f"首次上传含模型初始化耗时 {timings['cold_first_upload']['latency_ms']:.2f} ms，"
        f"独立预热上传耗时 {timings['warmup_upload']['latency_ms']:.2f} ms。",
        "",
        f"服务进程峰值 RSS 为 {timings['peak_rss_bytes'] / 1024 ** 2:.2f} MiB，"
        f"精确口径见 summary.json 中的 `peak_rss_method`。",
    ])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run(output, project, database, audit, groups, split, rules_version=None, evidence_scoring=EVIDENCE_V1):
    source = snapshot_source(project, output)
    selected = [row for group, rows in groups.items() if split in (group, "all") for row in rows]
    results = []
    started = perf_counter()
    with server(database, output / "server.log", MODELS, project=project, rules_version=rules_version) as (client, pid):
        ready_ms = (perf_counter() - started) * 1000
        if client.get("/health").json()["ocr_predict_calls"] != 0:
            raise RuntimeError("The benchmark needs an unused OCR process")
        cold = upload(client, SAMPLE)
        warmup = upload(client, SAMPLE)
        write_json(output / "warmup.json", {"cold_first_upload": cold, "warmup_upload": warmup})
        if not cold["ok"] or not warmup["ok"]:
            raise RuntimeError("Cold or warm-up upload failed; review warmup.json and server.log")
        process = psutil.Process(pid)
        measurements = [process.memory_info()]
        for index, row in enumerate(selected, 1):
            result = evaluate_sample(client, row, evidence_scoring)
            results.append(result)
            measurements.append(process.memory_info())
            print(f"{index}/{len(selected)} {row['id']} fields={sum(result['field_correct'].values())}"
                  f"/{len(result['field_correct'])}"
                  f" qa={sum(q['correct'] for q in result['questions'])}/{len(result['questions'])}", flush=True)
        count = client.get("/health").json()["ocr_predict_calls"]
        measurements.append(process.memory_info())

    with closing(sqlite3.connect(database)) as connection:
        persisted = {document_id: (json.loads(raw), version, json.loads(metadata))
                     for document_id, raw, version, metadata in connection.execute(
                         "SELECT id, snapshot, ocr_version, runtime FROM documents"
                     )}
    with (output / "samples.jsonl").open("w", encoding="utf-8") as lines:
        for row in results:
            if row["upload"]["ok"]:
                row["ocr_snapshot"] = persisted[row["upload"]["body"]["document_id"]][0]
            lines.write(json.dumps(row, ensure_ascii=False) + "\n")

    versions = {entry[1]: entry[2] for entry in persisted.values()}
    rules = sorted({response["body"]["version"] for row in results for response in
                    [row["fields"], *(q["response"] for q in row["questions"])] if response and response["ok"]})
    write_json(output / "versions.json", {
        **source, "ocr_versions": versions, "rules_versions": rules,
        "dataset_version": audit["dataset_version"], "manifest_sha256": audit["manifest_sha256"],
        "manifest_hash_method": audit.get("manifest_hash_method", "sha256"),
        "profile_id": PROFILE_ID, "split": split, "evidence_scoring": evidence_scoring,
        "python": platform.python_version(),
        "installed_distributions": dict(sorted((d.metadata["Name"], d.version) for d in distributions())),
        "cold_warmup_image_sha256": sha256(SAMPLE),
    })
    endpoints = {
        "预热后上传": performance([row["upload"] for row in results], len(results)),
        "字段读取": performance([row["fields"] for row in results], len(results)),
        "问答读取": performance([q["response"] for row in results for q in row["questions"]],
                               sum(len(row["questions"]) for row in results)),
    }
    platform_peak = platform.system() == "Windows"
    peak_bytes = max(value.peak_wset if platform_peak else value.rss for value in measurements)
    summary = {
        "dataset_version": audit["dataset_version"],
        "evidence_scoring": evidence_scoring,
        "quality": {"all": quality(results), **{name: quality([row for row in results if row["split"] == name])
                                              for name in groups if split in (name, "all")}},
        "performance": {
            "host": host(), "profile_id": PROFILE_ID, "concurrency": 1,
            "input_sizes": dict(Counter(f"{row['size'][0]}x{row['size'][1]}" for row in results)),
            "cold_start_ready_ms": ready_ms, "cold_first_upload": cold, "warmup_upload": warmup,
            "endpoints": endpoints, "ocr_predict_calls_including_cold_and_warmup": count,
            "peak_rss_bytes": peak_bytes,
            "peak_rss_method": "Windows process PeakWorkingSetSize" if platform_peak else "sampled RSS at sample boundaries",
        },
    }
    if evidence_scoring == EVIDENCE_V2:
        summary["evidence_comparison"] = evidence_comparison(results)
    write_json(output / "summary.json", summary)
    render_summary(output / "summary.md", summary)
    if any(item["errors"] or item["skipped"] for item in endpoints.values()):
        raise RuntimeError("One or more measured requests failed; responses and metrics were saved")
    if count != len(results) + 2 or len(versions) != 1 or len(rules) != 1:
        raise RuntimeError("Unexpected OCR count or version change; review the saved results")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=("synthetic", "real-cord"), default="synthetic")
    parser.add_argument("--cord-version", choices=("v1", "v2"), default="v1")
    parser.add_argument("--split", choices=("dev", "frozen", "all", "amount"), default="all")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--service-root", type=Path, default=ROOT)
    parser.add_argument("--rules-version", help="Select an isolated rule version for this evaluation")
    parser.add_argument("--evidence-scoring", choices=(EVIDENCE_V1, EVIDENCE_V2),
                        help="Default: fragments-v2 for amount, exact-v1 for historical splits")
    parser.add_argument("--audit-only", action="store_true")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--rescore", type=Path, help="Score both evidence versions on an existing run without HTTP or OCR")
    modes.add_argument("--dual-score", action="store_true", help="Also score both evidence versions after the HTTP run")
    args = parser.parse_args()
    output = args.output.resolve()
    scratch = (ROOT / ".service-data").resolve()
    real_cord = args.dataset == "real-cord"
    if real_cord and args.split == "amount":
        parser.error("The real-cord dataset has dev and frozen splits")
    if args.audit_only and (args.rescore or args.dual_score):
        parser.error("--audit-only cannot be combined with scoring")
    if real_cord and not (args.audit_only or args.rescore) and not output.is_relative_to(scratch):
        parser.error("Put real-cord runs under .service-data to keep the raw OCR snapshots local")
    output.mkdir(parents=True, exist_ok=True)
    audit_path = output / "overlap-audit.json"
    if real_cord:
        audit, groups = load_real_cord(DATA, audit_path, args.cord_version)
    else:
        audit, groups = load_audit(ROOT, DATA, audit_path, amount=args.split == "amount")
    if args.audit_only:
        return
    if args.rescore:
        rescore_run(args.rescore, output, audit, groups, args.split)
        return
    scratch.mkdir(exist_ok=True)
    rules_version = args.rules_version or ("receipt-rules-v1" if real_cord else None)
    with TemporaryDirectory(dir=scratch, prefix="receipt-eval-") as folder:
        evidence_scoring = args.evidence_scoring or (EVIDENCE_V2 if args.split == "amount" else EVIDENCE_V1)
        run(output, args.service_root.resolve(), Path(folder) / "eval.sqlite3", audit, groups, args.split,
            rules_version, evidence_scoring)
    if args.dual_score:
        rescore_run(output, output, audit, groups, args.split)


if __name__ == "__main__":
    main()
