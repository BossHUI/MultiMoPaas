"""OCR data shared by document features."""

from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from typing import Protocol

SNAPSHOT_CONTRACT = "ocr-snapshot-v1"


class OCRContractError(ValueError):
    """The backend result cannot be used as evidence for the submitted image."""


@dataclass(frozen=True)
class OCRLine:
    text: str
    confidence: float
    polygon: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class OCRSnapshot:
    """Single-page OCR in backend reading order and displayed original pixels."""

    lines: tuple[OCRLine, ...]
    model_files_sha256: dict[str, dict[str, str]]
    prediction_ms: float
    image_size: tuple[int, int] | None = None

    def __post_init__(self):
        if self.image_size is None:
            return  # Older persisted snapshots have no declared coordinate frame.
        width, height = self.image_size
        if any(type(size) is not int or size <= 0 for size in (width, height)):
            raise OCRContractError("Expected positive integer image dimensions")
        if not isfinite(self.prediction_ms) or self.prediction_ms < 0:
            raise OCRContractError("Invalid OCR prediction time")
        for index, line in enumerate(self.lines):
            if not isinstance(line.text, str) or not isfinite(line.confidence) or not 0 <= line.confidence <= 1:
                raise OCRContractError(f"Invalid text or confidence at OCR line {index}")
            points = line.polygon
            if len(points) != 4 or any(len(point) != 2 for point in points):
                raise OCRContractError(f"Expected a quadrilateral at OCR line {index}")
            if any(type(x) is not int or type(y) is not int or not (0 <= x <= width and 0 <= y <= height)
                   for x, y in points):
                raise OCRContractError(f"Polygon outside the displayed original image at OCR line {index}")
            signed_area = sum(x * next_y - y * next_x for (x, y), (next_x, next_y) in zip(points, points[1:] + points[:1]))
            if len(set(points)) != 4 or signed_area == 0:
                raise OCRContractError(f"Degenerate polygon at OCR line {index}")

    def metadata(self):
        if self.image_size is None:
            return None
        return {"contract": SNAPSHOT_CONTRACT, "image_size": self.image_size,
                "coordinate_space": "original_display_pixels", "reading_order": "backend"}

    @classmethod
    def from_dict(cls, raw):
        lines = tuple(OCRLine(line["text"], line["confidence"], tuple(map(tuple, line["polygon"])))
                      for line in raw["lines"])
        size = raw.get("image_size")
        return cls(lines, raw["model_files_sha256"], raw["prediction_ms"], tuple(size) if size is not None else None)


class OCRBackend(Protocol):
    predict_calls: int
    runtime: dict[str, object]

    def recognize(self, image: Path) -> OCRSnapshot: ...
