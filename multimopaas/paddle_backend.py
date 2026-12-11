"""Local PaddleOCR CPU adapter using the stage 0 models and settings."""

import hashlib
import platform
from importlib.metadata import version
from pathlib import Path
from time import perf_counter

from .image_frame import paddle_input
from .ocr import OCRContractError, OCRLine, OCRSnapshot

DETECTION = "PP-OCRv5_mobile_det"
RECOGNITION = "PP-OCRv5_mobile_rec"
CPU_THREADS = 4


def snapshot_from_result(result, image_size, model_hashes, prediction_ms):
    frame = result["doc_preprocessor_res"]["output_img"]
    if tuple(reversed(frame.shape[:2])) != image_size:
        raise OCRContractError("Paddle returned coordinates for a different image size")
    lines = tuple(
        OCRLine(text, float(score), tuple(map(tuple, polygon.tolist())))
        for text, score, polygon in zip(result["rec_texts"], result["rec_scores"], result["rec_polys"], strict=True)
    )
    return OCRSnapshot(lines, model_hashes, prediction_ms, image_size)


class PaddleCPU:
    def __init__(self, models: Path):
        model_dirs = {name: models / f"{name}_infer" for name in (DETECTION, RECOGNITION)}
        self.model_hashes = {
            name: {
                filename: hashlib.sha256((path / filename).read_bytes()).hexdigest()
                for filename in ("inference.json", "inference.pdiparams", "inference.yml")
            }
            for name, path in model_dirs.items()
        }
        import paddle
        from paddleocr import PaddleOCR

        paddle.set_device("cpu")
        if paddle.is_compiled_with_cuda() or paddle.get_device() != "cpu":
            raise RuntimeError("The OCR adapter requires the PaddlePaddle CPU build")
        self.runtime = {
            "python": platform.python_version(),
            **{name: version(name) for name in ("paddlepaddle", "paddleocr", "paddlex", "Pillow")},
            "device": paddle.get_device(),
            "cuda_build": paddle.is_compiled_with_cuda(),
            "cpu_threads": CPU_THREADS,
            "mkldnn": False,
        }
        self.predict_calls = 0
        started = perf_counter()
        self._pipeline = PaddleOCR(
            text_detection_model_name=DETECTION,
            text_detection_model_dir=str(model_dirs[DETECTION]),
            text_recognition_model_name=RECOGNITION,
            text_recognition_model_dir=str(model_dirs[RECOGNITION]),
            use_doc_orientation_classify=False,
            use_doc_unwarping=False,
            use_textline_orientation=False,
            device="cpu",
            cpu_threads=CPU_THREADS,
            enable_mkldnn=False,
        )
        self.initialization_ms = round((perf_counter() - started) * 1000, 3)

    def recognize(self, image: Path) -> OCRSnapshot:
        return self.recognize_frame(*paddle_input(image))

    def recognize_frame(self, input_, image_size) -> OCRSnapshot:
        started = perf_counter()
        self.predict_calls += 1
        (result,) = self._pipeline.predict(input_)
        elapsed = round((perf_counter() - started) * 1000, 3)
        return snapshot_from_result(result, image_size, self.model_hashes, elapsed)
