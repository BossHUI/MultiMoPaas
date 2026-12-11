"""Download and verify the two official PP-OCRv5 inference archives."""

import hashlib
import tarfile
from pathlib import Path
from urllib.request import urlopen

BASE_URL = (
    "https://paddle-model-ecology.bj.bcebos.com/paddlex/"
    "official_inference_model/paddle3.0.0"
)
ARCHIVES = {
    "PP-OCRv5_mobile_det_infer.tar": "50446e5d01ac2a73d5319c89513281f6578414c888c602f9af13f93feefffc58",
    "PP-OCRv5_mobile_rec_infer.tar": "566b9512b34e34a9f0db54d87b51fa5a0b9ed2cf1ab7e49728cc0b8b5a64f414",
}
ROOT = Path(__file__).resolve().parents[1] / ".ocr-models"


def main():
    ROOT.mkdir(exist_ok=True)
    for filename, expected_hash in ARCHIVES.items():
        archive = ROOT / filename
        if not archive.exists():
            with urlopen(f"{BASE_URL}/{filename}", timeout=60) as response:
                data = response.read()
            if hashlib.sha256(data).hexdigest() != expected_hash:
                raise RuntimeError(f"Download checksum mismatch for {filename}")
            archive.write_bytes(data)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != expected_hash:
            raise RuntimeError(f"Cached archive checksum mismatch for {archive}")
        with tarfile.open(archive) as model:
            model.extractall(ROOT, filter="data")
        print(f"{filename} sha256={expected_hash}")


if __name__ == "__main__":
    main()
