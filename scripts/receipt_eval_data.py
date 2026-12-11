"""Validate receipt evaluation manifests and score returned evidence."""

import hashlib
import json
import re
from functools import lru_cache
from itertools import combinations, permutations, product
from pathlib import Path
from unicodedata import normalize

from PIL import Image

FIELDS = ("date", "document_id", "total_including_tax")
FIELD_STATUSES = {"ok", "missing", "conflict"}
DHASH_MAX_DISTANCE = 5
EVIDENCE_MIN_IOU = 0.30
EVIDENCE_V1 = "exact-v1"
EVIDENCE_V2 = "fragments-v2"
MAX_EVIDENCE_FRAGMENTS = 3


def metric(values):
    values = list(values)
    return {"correct": sum(values), "total": len(values), "rate": sum(values) / len(values) if values else None}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def image_hashes(path, expected_size):
    with Image.open(path) as image:
        rgb = image.convert("RGB")
    if list(rgb.size) != expected_size:
        raise ValueError(f"Image dimensions changed: {path}")
    pixels = hashlib.sha256(f"{rgb.width}x{rgb.height}:".encode() + rgb.tobytes()).hexdigest()
    gray = rgb.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
    dhash = 0
    for row, column in product(range(8), range(8)):
        dhash = (dhash << 1) | (gray.getpixel((column, row)) > gray.getpixel((column + 1, row)))
    return pixels, dhash


def validate_annotation(row, *, partial=False):
    fields = set(row["fields"])
    if fields - set(FIELDS) or (not partial and fields != set(FIELDS)) or not row["questions"]:
        raise ValueError(f"Missing annotated fields or questions: {row['id']}")
    for field in row["fields"].values():
        if field["status"] not in FIELD_STATUSES or not valid_value(field["status"], field["value"]):
            raise ValueError(f"Invalid field status/value: {row['id']}")
    width, height = row["size"]
    for qa in row["questions"]:
        status, answer, evidence = qa["status"], qa["answer"], qa["evidence"]
        if status not in FIELD_STATUSES | {"unsupported"} or not valid_value(status, answer):
            raise ValueError(f"Invalid question status/answer: {row['id']}")
        if (status in {"ok", "conflict"}) != bool(evidence) or len(evidence) > 8:
            raise ValueError(f"Invalid evidence count: {row['id']}")
        if status == "conflict" and len(evidence) < 2:
            raise ValueError(f"Need two or more evidence entries for conflict: {row['id']}")
        for item in evidence:
            left, top, right, bottom = item["bbox"]
            if not item["text"] or not (0 <= left < right <= width and 0 <= top < bottom <= height):
                raise ValueError(f"Evidence box outside the image: {row['id']}")


def valid_value(status, value):
    if status == "ok":
        return isinstance(value, str) and bool(value.strip())
    return value is None


def load_audit(root, data_dir, output, *, amount=False):
    manifests = {split: data_dir / f"{split}.json" for split in ("dev", "frozen")}
    if amount:
        manifests["amount"] = data_dir / "amount.json"
    versions, rows, by_id = {}, {}, {}
    for split, manifest in manifests.items():
        data = json.loads(manifest.read_text(encoding="utf-8"))
        if data["schema_version"] != 1 or data["split"] != split or not data["samples"]:
            raise ValueError(f"Invalid or empty manifest: {manifest}")
        versions[split] = data["dataset_version"]
        rows[split] = []
        for row in data["samples"]:
            path = (root / row["image"]).resolve()
            if not path.is_relative_to(root.resolve()) or sha256(path) != row["sha256"]:
                raise ValueError(f"Unexpected path or SHA-256: {row['image']}")
            if row["id"] in by_id:
                raise ValueError(f"Duplicate sample ID: {row['id']}")
            validate_annotation(row)
            pixel_sha256, dhash = image_hashes(path, row["size"])
            row = {**row, "split": split, "pixel_sha256": pixel_sha256, "dhash": dhash}
            by_id[row["id"]] = row
            rows[split].append(row)
    if versions["dev"] != versions["frozen"]:
        raise ValueError("Both manifests must have the same dataset version")
    if amount and versions["amount"] == versions["dev"]:
        raise ValueError("The amount acceptance set must have its own dataset version")

    lineage_errors = []
    for row in by_id.values():
        parent_id = row["parent_id"]
        if parent_id:
            parent = by_id.get(parent_id)
            if parent is None or parent["variant"] != "original" or any(
                row[key] != parent[key] for key in ("split", "template_group", "original_group")
            ):
                lineage_errors.append({"sample": row["id"], "parent": parent_id})
        elif row["variant"] != "original" and not row["legacy_virtual_original"]:
            lineage_errors.append({"sample": row["id"], "parent": None})

    audit = {
        "dataset_version": versions["amount" if amount else "dev"],
        "manifest_sha256": {split: sha256(path) for split, path in manifests.items()},
        "counts": {split: len(items) for split, items in rows.items()},
        "template_counts": {split: len({r["template_group"] for r in items}) for split, items in rows.items()},
        "original_counts": {split: len({r["original_group"] for r in items}) for split, items in rows.items()},
        "lineage_errors": lineage_errors,
        **compare_splits(rows, "dev", "frozen"),
        "images": [
            {**{key: row[key] for key in ("id", "split", "sha256", "pixel_sha256", "parent_id", "original_group",
                                         "template_group", "variant", "legacy_virtual_original")},
             "dhash64": f"{row['dhash']:016x}"}
            for row in by_id.values()
        ],
    }
    comparisons = [audit]
    if amount:
        audit["amount_against"] = {split: compare_splits(rows, split, "amount") for split in ("dev", "frozen")}
        comparisons.extend(audit["amount_against"].values())
    write_json(output, audit)
    if lineage_errors or any(any(item["cross_split_overlap"].values()) or item["dhash_cross_split_flags"]
                             for item in comparisons):
        raise ValueError(f"Possible split contamination. Review {output}")
    return audit, rows


def compare_splits(rows, left_name, right_name):
    left, right = rows[left_name], rows[right_name]
    overlap = {key: sorted({r[key] for r in left} & {r[key] for r in right})
               for key in ("original_group", "template_group", "sha256", "pixel_sha256")}
    distances = [
        {left_name: a["id"], right_name: b["id"], "distance": (a["dhash"] ^ b["dhash"]).bit_count()}
        for a, b in product(left, right)
    ]
    return {
        "cross_split_overlap": overlap,
        "cross_split_image_pairs": len(distances),
        "dhash_max_distance_for_review": DHASH_MAX_DISTANCE,
        "dhash_nearest_cross_split_pair": min(distances, key=lambda item: item["distance"]),
        "dhash_cross_split_flags": [item for item in distances if item["distance"] <= DHASH_MAX_DISTANCE],
    }


def normalized_evidence_text(text):
    text = normalize("NFKC", text).strip().casefold()
    return re.sub(r"\s*:\s*", ":", " ".join(text.split()))


def bbox_iou(first, second):
    a_left, a_top, a_right, a_bottom = first
    b_left, b_top, b_right, b_bottom = second
    intersection = max(0, min(a_right, b_right) - max(a_left, b_left)) * max(0, min(a_bottom, b_bottom) - max(a_top, b_top))
    union = (a_right - a_left) * (a_bottom - a_top) + (b_right - b_left) * (b_bottom - b_top) - intersection
    return intersection / union if union > 0 else 0


def evidence_matches(expected, actual, version=EVIDENCE_V1):
    if version == EVIDENCE_V2:
        return fragment_evidence_matches(expected, actual)
    if version != EVIDENCE_V1:
        raise ValueError(f"Unknown evidence scorer: {version}")
    if len(expected) != len(actual):
        return False
    actual_boxes = []
    for item in actual:
        line = item["line"]
        xs, ys = zip(*line["polygon"])
        actual_boxes.append((normalized_evidence_text(line["text"]), (min(xs), min(ys), max(xs), max(ys))))
    return any(
        all(normalized_evidence_text(item["text"]) == text and bbox_iou(item["bbox"], box) >= EVIDENCE_MIN_IOU
            for item, (text, box) in zip(expected, ordered, strict=True))
        for ordered in permutations(actual_boxes)
    )


def intersection_box(a, b):
    return max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])


def area(box):
    left, top, right, bottom = box
    return max(0, right - left) * max(0, bottom - top)


def union_area(boxes):
    # Inclusion-exclusion for up to three rectangles, excluding gaps between pieces.
    return sum(
        (-1) ** (length + 1) * area((max(b[0] for b in part), max(b[1] for b in part),
                                     min(b[2] for b in part), min(b[3] for b in part)))
        for length in range(1, len(boxes) + 1) for part in combinations(boxes, length)
    )


def aligned_neighbors(first, second):
    width = min(first[2] - first[0], second[2] - second[0])
    first_h, second_h = first[3] - first[1], second[3] - second[1]
    overlap = min(first[3], second[3]) - max(first[1], second[1])
    gap = second[0] - first[2]
    return (overlap >= 0.50 * min(first_h, second_h)
            and -0.50 * width <= gap <= 1.50 * max(first_h, second_h)
            and first[0] < second[0] and first[2] < second[2])


def fragment_evidence_matches(expected, actual):
    if not expected:
        return not actual
    if not len(expected) <= len(actual) <= len(expected) * MAX_EVIDENCE_FRAGMENTS:
        return False
    if len({item["line_index"] for item in actual}) != len(actual):
        return False

    indexed = []
    for index, item in enumerate(actual):
        line = item["line"]
        if not line["polygon"] or not line["text"].strip():
            return False
        xs, ys = zip(*line["polygon"])
        box = (min(xs), min(ys), max(xs), max(ys))
        if not area(box):
            return False
        indexed.append((box, line["text"].strip(), 1 << index))
    indexed.sort(key=lambda item: item[0])

    groups = []
    for ref in expected:
        text, target = normalized_evidence_text(ref["text"]), ref["bbox"]
        matching = [mask for box, part, mask in indexed
                    if normalized_evidence_text(part) == text and bbox_iou(box, target) >= EVIDENCE_MIN_IOU]
        nearby = [item for item in indexed if area(intersection_box(item[0], target)) >= 0.50 * area(item[0])]
        for length in range(2, MAX_EVIDENCE_FRAGMENTS + 1):
            for group in combinations(nearby, length):
                boxes, parts, masks = zip(*group)
                if not all(aligned_neighbors(a, b) for a, b in zip(boxes, boxes[1:])):
                    continue
                # Join at OCR boundaries only. Keep spaces within each original string.
                if not any(normalized_evidence_text(parts[0] + "".join(
                    separator + part for separator, part in zip(separators, parts[1:], strict=True)
                )) == text for separators in product(("", " "), repeat=length - 1)):
                    continue
                intersection = union_area([intersection_box(box, target) for box in boxes])
                iou = intersection / (union_area(boxes) + area(target) - intersection)
                if iou >= EVIDENCE_MIN_IOU:
                    matching.append(sum(masks))
        if not matching:
            return False
        groups.append(matching)
    groups.sort(key=len)

    @lru_cache(maxsize=None)
    def covers_all(index, unused):
        if index == len(groups):
            return unused == 0
        return any(mask & unused == mask and covers_all(index + 1, unused ^ mask) for mask in groups[index])

    return covers_all(0, (1 << len(indexed)) - 1)
