"""Build or audit the unassigned, publicly licensed CORD v2 receipt pool."""

import argparse
import hashlib
import io
import json
import re
from collections import Counter
from decimal import Decimal
from itertools import combinations
from pathlib import Path

from PIL import Image

from receipt_eval_data import DHASH_MAX_DISTANCE, image_hashes, sha256, write_json

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "samples/receipt-eval"
STORAGE = ROOT / ".service-data/real-receipts/cord-v2/images"
SELECTION = DATA / "real-cord-selection.json"
MANIFEST = DATA / "real-cord-pool.json"
SOURCE = {
    "id": "naver-clova-ix/cord-v2",
    "publisher": "NAVER CLOVA and the CORD authors",
    "title": "CORD: A Consolidated Receipt Dataset for Post-OCR Parsing",
    "dataset_url": "https://huggingface.co/datasets/naver-clova-ix/cord-v2",
    "annotation_reference": "https://github.com/clovaai/cord",
    "license": "CC-BY-4.0",
    "license_url": "https://creativecommons.org/licenses/by/4.0/",
    "uses": ["annotation", "local_ocr", "evaluation"],
    "revision": "7f0115a4b758a71d6473b8d085751692da2fef98",
    "upstream_split": "test",
    "shard": "test-00000-of-00001-9c204eb3f4e11791.parquet",
    "shard_sha256": "51c65f1788faff392abe2a0b55b023eb23e9be551c509138eaa3a832514224e7",
}
KINDS = {
    "total.total_price": "printed_total",
    "sub_total.subtotal_price": "subtotal",
    "sub_total.tax_price": "tax",
    "sub_total.discount_price": "discount",
    "sub_total.service_price": "service",
    "sub_total.othersvc_price": "other_charge",
    "total.cashprice": "cash",
    "total.changeprice": "change",
    "total.creditcardprice": "card_payment",
    "total.emoneyprice": "electronic_payment",
    "total.total_etc": "other_total_section",
    "menu.price": "line_amount",
    "menu.itemsubtotal": "line_amount",
    "menu.unitprice": "unit_price",
    "menu.discountprice": "line_discount",
}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def parse_idr(text):
    value = re.sub(r"^rp\.?", "", re.sub(r"\s+", "", text), flags=re.IGNORECASE).removesuffix(",-")
    if value.startswith("(") and value.endswith(")"):
        value = "-" + value[1:-1]
    # Prefer the printed Indonesian grouping. Accept a second convention only when unambiguous.
    for group, decimal in ((".", ","), (",", ".")):
        group_re, decimal_re = re.escape(group), re.escape(decimal)
        pattern = rf"[+-]?(?:[0-9]+|[0-9]{{1,3}}(?:{group_re}[0-9]{{3}})+)(?:{decimal_re}[0-9]{{2}})?"
        if re.fullmatch(pattern, value):
            amount = Decimal(value.replace(group, "").replace(decimal, "."))
            return format(amount or Decimal(0), ".2f")
    return None


def evidence_box(words):
    xs, ys = zip(*(point for word in words for point in word["quad"]))
    return [min(xs), min(ys), max(xs), max(ys)]


def money_evidence(ground_truth, size):
    width, height = size
    candidates = []
    for index, line in enumerate(ground_truth["valid_line"]):
        category = line["category"]
        if category not in KINDS:
            continue
        words = [{
            "text": item["text"],
            "role": "label" if item.get("is_key") == 1 else "value",
            "quad": [[item["quad"][f"x{i}"], item["quad"][f"y{i}"]] for i in range(1, 5)],
        } for item in line["words"] if item["text"].strip()]
        if KINDS[category] == "card_payment":
            words = [word for word in words if word["role"] == "value"]
        if not words:
            continue
        box = evidence_box(words)
        if not (0 <= box[0] < box[2] <= width and 0 <= box[1] < box[3] <= height):
            raise ValueError(f"Amount box {index} outside the upstream image")
        numeric = " ".join(w["text"] for w in words if w["role"] == "value")
        candidates.append({
            "id": f"line-{index}", "kind": KINDS[category], "source_category": category,
            "row_id": line.get("row_id"), "group_id": line.get("group_id"),
            "text": " ".join(w["text"] for w in words), "bbox": box, "words": words,
            "value": parse_idr(numeric),
        })
    return candidates


def tax_basis_matches(candidates, gold):
    kinds = tuple(item["kind"] for item in candidates)
    return (kinds in (("subtotal", "tax"), ("subtotal", "tax", "service"))
            and all(item["value"] is not None for item in candidates)
            and sum(Decimal(item["value"]) for item in candidates) == Decimal(gold))


def controlled_image(image_ref):
    storage = STORAGE.resolve()
    path = (ROOT / image_ref).resolve()
    if not storage.is_relative_to(ROOT.resolve()) or not path.is_relative_to(storage):
        raise ValueError(f"Image reference is outside the local receipt cache: {image_ref}")
    return path


def build_sample(row_index, original, reviewed):
    truth = json.loads(original["ground_truth"])
    metadata = truth["meta"]
    raw = original["image"]["bytes"]
    with Image.open(io.BytesIO(raw)) as image:
        size = list(image.size)
        suffix = {"PNG": ".png", "JPEG": ".jpg"}[image.format]
    if size != [metadata["image_size"]["width"], metadata["image_size"]["height"]]:
        raise ValueError(f"Upstream image dimensions disagree at row {row_index}")
    evidence = money_evidence(truth, size)
    gold = reviewed["receipt_total"]
    structured = parse_idr(truth["gt_parse"]["total"]["total_price"])
    by_id = {item["id"]: item for item in evidence}
    total = [by_id[ref] for ref in reviewed["total_evidence"]]
    if not total or gold != structured or any(item["kind"] != "printed_total" or item["value"] != gold for item in total):
        raise ValueError(f"Reviewed total disagrees with upstream value or selected evidence at row {row_index}")
    taxes = reviewed.get("tax_basis")
    amount_label = {"status": "unlabeled", "value": None, "evidence_ids": [],
                    "reason": "The released total does not by itself establish the tax basis."}
    if taxes:
        basis = [by_id[taxes[key]] for key in ("subtotal", "tax", "service") if key in taxes]
        if not tax_basis_matches(basis, gold):
            raise ValueError(f"Printed subtotal, tax and any service charge do not reconcile at row {row_index}")
        amount_label = {
            "status": "ok", "value": gold, "evidence_ids": reviewed["total_evidence"],
            "basis": "reviewed_printed_subtotal_and_tax_components",
            "basis_evidence_ids": [item["id"] for item in basis],
        }

    sample_id = f"cord-v2-test-{row_index:03}"
    path = controlled_image(STORAGE.relative_to(ROOT) / f"{sample_id}{suffix}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    pixels, dhash = image_hashes(path, size)
    return {
        "id": sample_id, "image_ref": path.relative_to(ROOT).as_posix(), "size": size,
        "sha256": hashlib.sha256(raw).hexdigest(), "pixel_sha256": pixels, "dhash64": f"{dhash:016x}",
        "source_row": row_index, "upstream_image_id": metadata["image_id"],
        "original_group": f"cord-v2-original:{metadata['image_id']}",
        "template_group": reviewed["template_group"], "merchant_group": reviewed.get("merchant_group"),
        "parent_id": None, "variant": "original", "language": "id", "currency": "IDR",
        "currency_basis": "CORD collection locale and printed amount format",
        "difficulty": reviewed["difficulty"], "tags": reviewed["tags"], "review_note": reviewed["review_note"],
        "receipt_total": {"status": "ok", "value": gold, "evidence_ids": reviewed["total_evidence"]},
        "fields": {
            "date": {"status": "unlabeled", "value": None},
            "document_id": {"status": "unlabeled", "value": None},
            "total_including_tax": amount_label,
        },
        "amount_candidates": evidence,
    }


def build(parquet_path, version="v1"):
    # Keep Parquet tooling separate from the runtime and the offline verification path.
    import pyarrow.parquet as pq

    with parquet_path.open("rb") as raw:
        if hashlib.file_digest(raw, "sha256").hexdigest() != SOURCE["shard_sha256"]:
            raise ValueError("Parquet SHA-256 does not match the pinned CORD v2 test shard")
    reviewed = read_json(SELECTION if version == "v1" else DATA / f"real-cord-selection-{version}.json")
    review_version = f"receipt-real-cord-review-{version}"
    selection = {row["source_row"]: row for row in reviewed["samples"]}
    if reviewed["selection_version"] != review_version or not selection or len(selection) != len(reviewed["samples"]):
        raise ValueError("Expected a versioned review with unique source rows")
    imports = []
    index = 0
    for batch in pq.ParquetFile(parquet_path).iter_batches(batch_size=4, columns=["image", "ground_truth"]):
        for row in batch.to_pylist():
            if index in selection:
                imports.append(build_sample(index, row, selection[index]))
            index += 1
        if len(imports) == len(selection):
            break
    if len(imports) != len(selection):
        raise ValueError("Some reviewed source rows are missing from the shard")
    return {"schema_version": 1, "dataset_version": f"receipt-real-cord-pool-{version}", "selection_version": review_version,
            "split": "unassigned", "image_publication": "controlled_reference", "source": SOURCE, "samples": imports}


def verify(pool, version="v1"):
    if (pool["schema_version"], pool["dataset_version"], pool["selection_version"], pool["split"]) != (
        1, f"receipt-real-cord-pool-{version}", f"receipt-real-cord-review-{version}", "unassigned"
    ) or pool["source"] != SOURCE or not pool["samples"]:
        raise ValueError("Expected the pinned unassigned CORD pool")
    rows = pool["samples"]
    for key in ("id", "source_row", "original_group", "sha256", "pixel_sha256"):
        if len({row[key] for row in rows}) != len(rows):
            raise ValueError(f"Repeated {key} in the original-only receipt pool")
    for row in rows:
        path = controlled_image(row["image_ref"])
        pixels, dhash = image_hashes(path, row["size"])
        if (sha256(path), pixels, f"{dhash:016x}") != (row["sha256"], row["pixel_sha256"], row["dhash64"]):
            raise ValueError(f"Image or pixel hash mismatch: {row['id']}")
        if row["variant"] != "original" or row["parent_id"] is not None or not row["template_group"]:
            raise ValueError(f"Invalid original grouping: {row['id']}")
        evidence = {item["id"]: item for item in row["amount_candidates"]}
        if len(evidence) != len(row["amount_candidates"]):
            raise ValueError(f"Repeated evidence ID: {row['id']}")
        width, height = row["size"]
        for item in evidence.values():
            left, top, right, bottom = item["bbox"]
            if (not item["text"] or not item["words"] or item["bbox"] != evidence_box(item["words"])
                    or not (0 <= left < right <= width and 0 <= top < bottom <= height)):
                raise ValueError(f"Invalid evidence region: {row['id']} {item['id']}")
        printed = row["receipt_total"]
        inclusive = row["fields"]["total_including_tax"]
        if printed["status"] != "ok":
            raise ValueError(f"Missing reviewed printed total: {row['id']}")
        for label in (printed, inclusive):
            if label["status"] == "ok":
                refs = [evidence[ref] for ref in label["evidence_ids"]]
                if not refs or any(item["kind"] != "printed_total" or item["value"] != label["value"] for item in refs):
                    raise ValueError(f"Amount label and cited evidence disagree: {row['id']}")
                if label is inclusive:
                    basis = [evidence[ref] for ref in label.get("basis_evidence_ids", [])]
                    if not tax_basis_matches(basis, label["value"]):
                        raise ValueError(f"Tax basis check failed: {row['id']}")
            elif label["status"] != "unlabeled" or label["value"] is not None or label["evidence_ids"]:
                raise ValueError(f"Invalid unlabeled amount: {row['id']}")
    near = []
    for left, right in combinations(rows, 2):
        distance = (int(left["dhash64"], 16) ^ int(right["dhash64"], 16)).bit_count()
        if distance <= DHASH_MAX_DISTANCE:
            near.append({"first": left["id"], "second": right["id"], "distance": distance})
    return {
        "dataset_version": pool["dataset_version"], "split": pool["split"], "images_verified": len(rows),
        "original_groups": len({row["original_group"] for row in rows}),
        "template_groups": len({row["template_group"] for row in rows}),
        "label_counts": dict(Counter(row["fields"]["total_including_tax"]["status"] for row in rows)),
        "candidate_kind_counts": dict(Counter(item["kind"] for row in rows for item in row["amount_candidates"])),
        "near_duplicate_review_flags_within_pool": near,
        "dhash_review_distance": DHASH_MAX_DISTANCE,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parquet", type=Path, help="Rebuild from the pinned upstream test shard")
    parser.add_argument("--version", choices=("v1", "v2"), default="v1")
    parser.add_argument("--audit", type=Path, help="Save the local verification report")
    args = parser.parse_args()
    manifest = MANIFEST if args.version == "v1" else DATA / f"real-cord-pool-{args.version}.json"
    pool = build(args.parquet, args.version) if args.parquet else read_json(manifest)
    audit = verify(pool, args.version)
    if args.parquet:
        write_json(manifest, pool)
    if args.audit:
        args.audit.parent.mkdir(parents=True, exist_ok=True)
        write_json(args.audit, {**audit, "manifest_sha256": sha256(manifest)})
    print(json.dumps(audit, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
