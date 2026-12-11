"""Build visually reviewed date, receipt-ID, and amount edge-case gold labels."""

import argparse
import hashlib
import io
import json
import re
from datetime import datetime
from pathlib import Path

from PIL import Image

from prepare_cord_receipts import DATA, ROOT, SOURCE, money_evidence, tax_basis_matches
from prepare_real_independent import SHARD, SHARD_SHA256
from receipt_eval_data import compare_splits, image_hashes, validate_annotation, write_json

SROIE = {
    "id": "jsdnrs/ICDAR2019-SROIE",
    "publisher": "ICDAR 2019 SROIE authors (Huang et al.); Hugging Face mirror by jsdnrs",
    "source_url": "https://github.com/jsdnrs/ICDAR2019-SROIE/blob/main/DATASET.md",
    "revision": "bffe40c26759f3376ec2b3ae9031dbba54cd587c",
    "shard": "test-00000-of-00001.parquet",
    "shard_sha256": "04f8f31b45944cc6e6459a7a95c851a721fc93ffec0a5c29ece9ded734a684c2",
    "license": "CC-BY-4.0",
}
REVIEW = {
    0: ("X00016469670", (12, 13), (10, 11), "PEGIV-1030765"),
    2: ("X51005200931", (11,), (9,), "CS00082258"),
    3: ("X51005230605", (15,), (9,), "19729058"),
    11: ("X51005288570", (12, 13, 15, 16), (10, 11), "K0131800235697"),
    15: ("X51005361906", (10,), (9,), "CS1801/27175"),
    23: ("X51005433556", (10,), (11,), "003-1220845"),
    27: ("X51005442366", (4,), (3,), "REC-0014888"),
    58: ("X51005663307", (10,), (7, 8), "T01-006194"),
}
MISSING = 49
COMPOSITE = {45: ("line-15", ("line-12", "line-14", "line-13")),
             67: ("line-15", ("line-13", "line-14"))}
STORE = ROOT / ".service-data/real-receipts/field-coverage-v1"
OUT = DATA / "real-field-coverage-v1.json"
QUESTIONS = {"date": "开票日期是什么？", "document_id": "单据编号是多少？", "total_including_tax": "含税合计是多少？"}
DATE_PATTERN = re.compile(r"(?<!\d)\d{1,2}([/.-])\d{1,2}\1(?:\d{4}|\d{2})(?!\d)")
ID_PATTERN = re.compile(r"(?:tax\s+)?(?:receipt\s*(?:no\.?|number|#)|invoice\s+no\.?)[\s:.]*(.+)$", re.I)


def reviewed_rows(path, expected_hash, selected, columns):
    import pyarrow.parquet as pq

    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected_hash:
            raise ValueError(f"Source checksum mismatch: {path}")
    rows = (row for batch in pq.ParquetFile(path).iter_batches(batch_size=4, columns=columns)
            for row in batch.to_pylist())
    selected_rows = {}
    for index, row in enumerate(rows):
        if index in selected:
            selected_rows[index] = row
        if len(selected_rows) == len(selected):
            return selected_rows
    raise ValueError(f"Missing reviewed rows in {path}")


def long_date(printed):
    parts = re.split("[/.-]", printed)
    if len(parts[-1]) == 2:
        parts[-1] = "20" + parts[-1]  # The reviewed receipt uses a year in the 2010s.
    return datetime.strptime("/".join(parts), "%d/%m/%Y").date().isoformat()


def source_image(sample_id, raw):
    with Image.open(io.BytesIO(raw)) as image:
        path = STORE / (sample_id + {"JPEG": ".jpg", "PNG": ".png"}[image.format])
        size = list(image.size)
    path.write_bytes(raw)
    pixels, dhash = image_hashes(path, size)
    return {"image_ref": path.relative_to(ROOT).as_posix(), "size": size,
            "sha256": hashlib.sha256(raw).hexdigest(), "pixel_sha256": pixels, "dhash64": f"{dhash:016x}"}


def sroie_references(row, indices, width, height):
    evidence = []
    for index in indices:
        x0, y0, x1, y1 = row["bboxes"][index]
        if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
            raise ValueError("SROIE evidence falls outside the original image")
        evidence.append({"id": f"word-{index}", "text": row["words"][index], "bbox": [x0, y0, x1, y1]})
    return evidence


def verified_sample(index, row):
    key, date_indices, id_indices, reviewed_id = REVIEW[index]
    if row["key"] != key:
        raise ValueError(f"Unexpected source ID at row {index}")
    sample_id = f"sroie-test-{key}"
    file_info = source_image(sample_id, row["image"]["bytes"])
    width, height = file_info["size"]
    if row["image_size"] != {"width": width, "height": height}:
        raise ValueError(f"Image size differs from upstream: {key}")
    # Keep the annotated printed forms alongside the canonical values.
    date_refs = sroie_references(row, date_indices, width, height)
    id_refs = sroie_references(row, id_indices, width, height)
    dates = [match.group() for ref in date_refs for match in DATE_PATTERN.finditer(ref["text"])]
    annotated_date = row["entities"]["date"]
    if not dates or any(long_date(value) != long_date(annotated_date) for value in dates):
        raise ValueError(f"Date evidence disagrees with source annotation: {key}")
    id_line = " ".join(ref["text"] for ref in id_refs)
    match = ID_PATTERN.fullmatch(id_line)
    if not match or match[1].strip().lstrip(":").strip() != reviewed_id:
        raise ValueError(f"Cannot locate the reviewed receipt identifier: {key}")
    return {"id": sample_id, "source": "sroie", "source_row": index, "source_key": key,
            "origin_groups": [sample_id], "variant": "original", **file_info,
            "fields": {
                "date": {"status": "ok", "value": long_date(annotated_date), "evidence": date_refs},
                "document_id": {"status": "ok", "value": reviewed_id, "evidence": id_refs},
            }}


def cord_blank_total(row):
    sample_id = f"cord-v2-validation-{MISSING:03}"
    file_info = source_image(sample_id, row["image"]["bytes"])
    truth = json.loads(row["ground_truth"])
    references = [a for a in money_evidence(truth, file_info["size"]) if a["kind"] in {"subtotal", "tax", "cash"}]
    if "total_price" in truth["gt_parse"].get("total", {}) or {a["kind"] for a in references} != {"subtotal", "tax", "cash"}:
        raise ValueError("The reviewed native missing case no longer matches source")
    return {"id": sample_id, "source": "cord", "source_row": MISSING, "origin_groups": [sample_id],
            "variant": "original", **file_info, "fields": {"total_including_tax": {
                "status": "missing", "value": None, "evidence": [], "distractors": references,
                "reason": "The original has a subtotal, a tax, and cash tendered. No explicit total is printed.",
            }}}


def translate_evidence(reference, dx, dy):
    x0, y0, x1, y1 = reference["bbox"]
    return {**reference, "bbox": [x0 + dx, y0 + dy, x1 + dx, y1 + dy],
            "words": [{**word, "quad": [[x + dx, y + dy] for x, y in word["quad"]]} for word in reference["words"]]}


def cord_total_conflict(rows):
    records = []
    for index, (total_id, basis_ids) in COMPOSITE.items():
        row = rows[index]
        origin = f"cord-v2-validation-{index:03}"
        original = source_image(origin, row["image"]["bytes"])
        truth = json.loads(row["ground_truth"])
        amounts = {item["id"]: item for item in money_evidence(truth, original["size"])}
        total, basis = amounts[total_id], [amounts[ref] for ref in basis_ids]
        if not tax_basis_matches(basis, total["value"]):
            raise ValueError("Composite source does not explicitly reconcile with its taxes")
        with Image.open(io.BytesIO(row["image"]["bytes"])) as source:
            crop = (0, max(0, min(item["bbox"][1] for item in [*basis, total]) - 25),
                    source.width, min(source.height, total["bbox"][3] + 25))
            image = source.crop(crop).convert("RGB")
        records.append((origin, index, original, total, basis, crop, image))

    sample_id = "cord-v2-real-photo-composite-045-067"
    page = Image.new("RGB", (max(record[-1].width for record in records) + 64,
                             sum(record[-1].height for record in records) + 128), "white")
    refs, parents = [], []
    y = 36
    for origin, index, original, total, basis, crop, image in records:
        x = (page.width - image.width) // 2
        page.paste(image, (x, y))
        for amount in [total, *basis]:
            evidence = translate_evidence(amount, x - crop[0], y - crop[1])
            refs.append({**evidence, "id": f"{origin}:{amount['id']}", "origin_group": origin})
        parents.append({"origin_group": origin, "source_row": index, **original, "crop_xyxy": list(crop),
                        "paste_xy": [x, y]})
        y += image.height + 56
    with io.BytesIO() as encoded:
        page.save(encoded, format="PNG")
        file_info = source_image(sample_id, encoded.getvalue())
    totals = [item for item in refs if item["kind"] == "printed_total"]
    if len({item["value"] for item in totals}) != 2:
        raise ValueError("Two distinct printed totals are required in the conflict case")
    return {"id": sample_id, "source": "cord", "origin_groups": [info["origin_group"] for info in parents],
            "variant": "real_photo_composite", "parents": parents, **file_info, "fields": {"total_including_tax": {
                "status": "conflict", "value": None, "evidence": totals, "tax_basis": [
                    item for item in refs if item["kind"] != "printed_total"],
                "reason": "Two distinct genuine receipt fragments are present. No single receipt is specified.",
            }}}


def evaluation_row(sample):
    questions = []
    for name, label in sample["fields"].items():
        refs = label["evidence"]
        if name == "date" and sample.get("source_row") == 11:
            # The entry and exit dates coincide. The entry date suffices as primary evidence.
            refs = refs[:2]
        questions.append({"question": QUESTIONS[name], "status": label["status"], "answer": label["value"],
                          "evidence": [{key: ref[key] for key in ("text", "bbox")} for ref in refs]})
    row = {**sample, "image": sample["image_ref"], "questions": questions, "split": "field-coverage",
           "original_group": sample["origin_groups"][0] if sample["variant"] == "original" else sample["id"],
           "template_group": None, "difficulty": "reviewed", "tags": [sample["source"], sample["variant"]]}
    validate_annotation(row, partial=True)
    return row


def audit_origins(samples):
    frozen = json.loads((DATA / "real-independent-v1.json").read_text(encoding="utf-8"))["frozen"]
    prior = json.loads((DATA / "real-cord-pool-v2.json").read_text(encoding="utf-8"))["samples"]
    originals = []
    for sample in samples:
        members = sample.get("parents", [{**sample, "origin_group": sample["origin_groups"][0]}])
        for item in members:
            origin = item["origin_group"]
            originals.append({**item, "id": origin, "original_group": origin,
                              "template_group": None, "dhash": int(item["dhash64"], 16)})
    seen = {item["original_group"] for item in originals}
    if len(seen) != len(REVIEW) + 1 + len(COMPOSITE) or seen & {row["id"] for row in frozen}:
        raise ValueError("An original is reused across the annotated groups")
    historical = [{**item, "dhash": int(item["dhash64"], 16)} for item in [*prior, *frozen]]
    audit = compare_splits({"historical": historical, "coverage": originals}, "historical", "coverage")
    if any(audit["cross_split_overlap"].values()) or audit["dhash_cross_split_flags"]:
        raise ValueError("Gold coverage overlaps with prior or independent originals")
    return audit


def build(sroie, cord):
    STORE.mkdir(parents=True, exist_ok=True)
    receipts = reviewed_rows(sroie, SROIE["shard_sha256"], REVIEW, ["key", "image", "image_size", "words", "bboxes", "entities"])
    amount_rows = reviewed_rows(cord, SHARD_SHA256, {MISSING, *COMPOSITE}, ["image", "ground_truth"])
    samples = [verified_sample(index, row) for index, row in receipts.items()]
    samples.extend([cord_blank_total(amount_rows[MISSING]), cord_total_conflict(amount_rows)])
    return {"version": "receipt-real-field-coverage-v1", "scope": "gold coverage only",
            "sources": {"sroie": SROIE, "cord": {**SOURCE, "upstream_split": "validation",
                                                "shard": SHARD, "shard_sha256": SHARD_SHA256}},
            "overlap_audit": audit_origins(samples), "samples": [evaluation_row(sample) for sample in samples]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sroie_test", type=Path)
    parser.add_argument("cord_validation", type=Path)
    args = parser.parse_args()
    manifest = build(args.sroie_test, args.cord_validation)
    write_json(OUT, manifest)
    print(f"Prepared {len(manifest['samples'])} gold examples in {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()

