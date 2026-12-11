"""Build the independent CORD validation manifest before running OCR."""

import argparse
import hashlib
import io
import json
from itertools import product
from pathlib import Path

from PIL import Image

from prepare_cord_receipts import DATA, ROOT, STORAGE, SOURCE, money_evidence, parse_idr, tax_basis_matches
from receipt_eval_cord import evaluation_row, manifest_hash
from receipt_eval_data import image_hashes, write_json

SHARD = "validation-00000-of-00001-cc3c5779fe22e8ca.parquet"
SHARD_SHA256 = "0d0f6dac11fdcc549de2746aa9f53136a3bc22a2a1aff2b0b847f7622ad60c15"
# Visual layout selection from the pinned validation contact sheets, before model inference.
FROZEN_LAYOUTS = {
    5: "net-amount-tax-pale-print", 11: "wide-pb1-card-return", 13: "born-ga-heavy-cash-footer",
    21: "net-total-service-rp-banner", 22: "wide-faded-pb1-card", 23: "pajak-star-border-narrow",
    61: "compact-total-bayar", 62: "folded-pb1-bold-total", 70: "blue-dotted-takeout-footer",
}
MANIFEST = DATA / "real-independent-v1.json"
LOCK = DATA / "real-independent-lock-v1.json"
EXPERIMENT = {"baseline_rules": "receipt-rules-v3", "candidate_options": {"allow_comma_groups": True, "max_gap_heights": 20},
              "scorer_id": "receipt-amount-evidence-roles-v1"}


def build(path):
    import pyarrow.parquet as pq

    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != SHARD_SHA256:
            raise ValueError("CORD validation shard checksum mismatch")
    images = STORAGE / "validation"
    images.mkdir(parents=True, exist_ok=True)
    rows = []
    upstream = (row for group in pq.ParquetFile(path).iter_batches(batch_size=4, columns=["image", "ground_truth"])
                for row in group.to_pylist())
    for index, row in enumerate(upstream):
        if index not in FROZEN_LAYOUTS:
            continue
        truth = json.loads(row["ground_truth"])
        raw = row["image"]["bytes"]
        with Image.open(io.BytesIO(raw)) as image:
            size = list(image.size)
            suffix = {"JPEG": ".jpg", "PNG": ".png"}[image.format]
        if len(raw) > 8 * 1024**2 or size[0] * size[1] > 16_000_000:
            raise ValueError(f"Upload limits exceeded: {index}")
        amounts = money_evidence(truth, size)
        total = parse_idr(truth["gt_parse"]["total"]["total_price"])
        gold, = [item for item in amounts if item["kind"] == "printed_total" and item["value"] == total]
        if {word["role"] for word in gold["words"]} != {"label", "value"}:
            raise ValueError(f"Cannot locate both printed roles: {index}")
        candidates = {kind: [a for a in amounts if a["kind"] == kind and a["value"] is not None]
                      for kind in ("subtotal", "tax", "service")}
        basis = next(([item for item in group if item] for group in product(
            candidates["subtotal"], candidates["tax"], candidates["service"] or [None])
                      if tax_basis_matches([item for item in group if item], total)), [])
        if not basis:
            raise ValueError(f"Printed tax components do not reconcile: {index}")
        sample_id = f"cord-v2-validation-{index:03}"
        image_path = images / (sample_id + suffix)
        image_path.write_bytes(raw)
        pixels, dhash = image_hashes(image_path, size)
        sample = {"id": sample_id, "image_ref": image_path.relative_to(ROOT).as_posix(), "size": size,
                  "sha256": hashlib.sha256(raw).hexdigest(), "pixel_sha256": pixels, "dhash64": f"{dhash:016x}",
                  "source_row": index, "original_group": sample_id,
                  "template_group": f"validation:{FROZEN_LAYOUTS[index]}", "variant": "original",
                  "difficulty": "reviewed", "tags": ["real", "tax_basis_verified"], "amount_candidates": amounts,
                  "fields": {"total_including_tax": {"status": "ok", "value": total, "evidence_ids": [gold["id"]]}},
                  "amount_reference": gold, "tax_basis": basis}
        rows.append(evaluation_row(sample, "frozen"))
        if len(rows) == len(FROZEN_LAYOUTS):
            break
    if len(rows) != len(FROZEN_LAYOUTS):
        raise ValueError("Validation shard does not contain the full selection")
    return {"version": "receipt-real-independent-v1", "source": {**SOURCE, "upstream_split": "validation",
                                                                    "shard": SHARD, "shard_sha256": SHARD_SHA256},
            "frozen": rows, "coverage": []}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("shard", type=Path)
    args = parser.parse_args()
    manifest = build(args.shard)
    write_json(MANIFEST, manifest)
    write_json(LOCK, {**EXPERIMENT, "manifest_sha256": manifest_hash(MANIFEST), "frozen_on": "2026-12-11",
                      "scorer_sha256": manifest_hash(Path(__file__).with_name("receipt_amount_evidence.py")),
                      "receipt_rule_sha256": manifest_hash(ROOT / "multimopaas/receipt.py"),
                      "ocr_adapter_sha256": manifest_hash(ROOT / "multimopaas/paddle_backend.py")})
    print(f"Prepared {len(manifest['frozen'])} originally photographed receipts")


if __name__ == "__main__":
    main()
