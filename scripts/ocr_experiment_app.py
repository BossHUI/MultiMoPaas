"""Isolated HTTP service for the scale-only development experiment."""

import os
from dataclasses import replace
from pathlib import Path

from numpy import asarray
from PIL import Image, ImageOps

from multimopaas.api import create_app
from multimopaas.paddle_backend import PaddleCPU
from multimopaas.release_state import startup_rules

SCALE = int(os.environ["MULTIMOPAAS_EXPERIMENT_SCALE"])
if SCALE not in (1, 2):
    raise ValueError("The experiment supports scale 1 or 2")


class ScaleExperimentCPU(PaddleCPU):
    def __init__(self, models):
        super().__init__(models)
        self.runtime.update(experiment_scale=SCALE, experiment_raster="upright-rgb-to-bgr-lanczos-v1")

    def recognize(self, image):
        with Image.open(image) as source:
            raster = ImageOps.exif_transpose(source).convert("RGB")
        original_size = raster.size
        if SCALE != 1:
            raster = raster.resize(tuple(value * SCALE for value in original_size), Image.Resampling.LANCZOS)
        snapshot = self.recognize_frame(asarray(raster)[:, :, ::-1].copy(), raster.size)
        if SCALE == 1:
            return snapshot
        lines = tuple(replace(line, polygon=tuple((round(x / SCALE), round(y / SCALE)) for x, y in line.polygon))
                      for line in snapshot.lines)
        return replace(snapshot, lines=lines, image_size=original_size)


app = create_app(Path(os.environ["MULTIMOPAAS_DB"]), Path(os.environ["MULTIMOPAAS_MODELS"]), startup_rules(),
                 backend_factory=ScaleExperimentCPU)
