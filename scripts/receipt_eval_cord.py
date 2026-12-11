"""Load locked CORD membership and project reviewed labels onto the receipt benchmark."""

import hashlib
from collections import Counter

from prepare_cord_receipts import read_json, verify
from receipt_eval_data import compare_splits, validate_annotation, write_json

VERSION_PREFIX = "receipt-real-cord-splits-"
HASH_METHOD = "sha256-utf8-lf"
SPLITS = ("dev", "frozen")
TOTAL = "total_including_tax"


def manifest_hash(path):
    # Normalize newlines so a Windows checkout and a Unix checkout share a lock.
    return hashlib.sha256(path.read_text(encoding="utf-8").encode("utf-8")).hexdigest()


def evaluation_row(sample, split):
    fields = {field: {"status": label["status"], "value": label["value"]}
              for field, label in sample["fields"].items() if label["status"] != "unlabeled"}
    questions = [{"question": "商家的地址是什么？", "status": "unsupported", "answer": None, "evidence": []}]
    if TOTAL in fields:
        label = sample["fields"][TOTAL]
        candidates = {item["id"]: item for item in sample["amount_candidates"]}
        questions.insert(0, {
            "question": "含税合计是多少？", "status": "ok", "answer": label["value"],
            "evidence": [{key: candidates[ref][key] for key in ("text", "bbox")} for ref in label["evidence_ids"]],
        })
    return {**sample, "split": split, "image": sample["image_ref"], "dhash": int(sample["dhash64"], 16),
            "fields": fields, "questions": questions}


def load_real_cord(data_dir, output, version="v1"):
    dataset = VERSION_PREFIX + version
    lock_path = data_dir / f"real-cord-lock-{version}.json"
    lock = read_json(lock_path)
    if (lock["schema_version"], lock["dataset_version"], lock["hash_method"]) != (1, dataset, HASH_METHOD):
        raise ValueError(f"Unsupported freeze lock: {lock_path}")
    pool_name = "real-cord-pool.json" if version == "v1" else f"real-cord-pool-{version}.json"
    paths = {"pool": data_dir / pool_name, **{split: data_dir / f"real-cord-{split}-{version}.json" for split in SPLITS}}
    hashes = {name: manifest_hash(path) for name, path in paths.items()}
    if hashes != lock["manifest_sha256"]:
        changed = [name for name in hashes if hashes[name] != lock["manifest_sha256"].get(name)]
        raise ValueError(f"CORD manifests do not match the freeze lock: {', '.join(changed)}")

    pool = read_json(paths["pool"])
    verify(pool, version)
    samples = {sample["id"]: sample for sample in pool["samples"]}
    groups, assigned = {}, set()
    for split in SPLITS:
        membership = read_json(paths[split])
        ids = membership["sample_ids"]
        if (membership["schema_version"], membership["dataset_version"], membership["split"]) != (1, dataset, split):
            raise ValueError(f"Invalid membership header: {paths[split]}")
        if not ids or len(set(ids)) != len(ids) or set(ids) & assigned or set(ids) - samples.keys():
            raise ValueError(f"Empty, repeated or unknown sample membership: {paths[split]}")
        groups[split] = [evaluation_row(samples[sample_id], split) for sample_id in ids]
        for row in groups[split]:
            validate_annotation(row, partial=True)
        assigned.update(ids)
    if assigned != samples.keys():
        raise ValueError("The locked membership must account for all receipts in the pool")

    audit = {
        "dataset_version": dataset, "pool_version": pool["dataset_version"], "frozen_on": lock["frozen_on"],
        "manifest_hash_method": HASH_METHOD, "manifest_sha256": {**hashes, "lock": manifest_hash(lock_path)},
        "counts": {split: len(rows) for split, rows in groups.items()},
        "original_counts": {split: len({row["original_group"] for row in rows}) for split, rows in groups.items()},
        "template_counts": {split: len({row["template_group"] for row in rows}) for split, rows in groups.items()},
        "annotated_inclusive_totals": {split: sum(TOTAL in row["fields"] for row in rows)
                                       for split, rows in groups.items()},
        "tag_counts": {split: dict(Counter(tag for row in rows for tag in row["tags"]))
                       for split, rows in groups.items()},
        "images": [{key: row[key] for key in ("id", "split", "original_group", "template_group", "sha256",
                                               "pixel_sha256", "dhash64", "variant", "parent_id")}
                   for rows in groups.values() for row in rows],
        **compare_splits(groups, *SPLITS),
    }
    write_json(output, audit)
    if any(audit["cross_split_overlap"].values()) or audit["dhash_cross_split_flags"]:
        raise ValueError(f"Possible CORD split contamination. Review {output}")
    return audit, groups
