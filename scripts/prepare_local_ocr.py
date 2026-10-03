"""Download and warm the optional RapidOCR model files explicitly.

Runtime OCR never calls this script or any download API.  Run this during image
or environment preparation, with network access available, if the RapidOCR
wheel does not already contain its models.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _download(rapidocr: object, model_dir: Path) -> None:
    from rapidocr.utils.download_models import download_models

    config_path = Path(getattr(rapidocr, "__file__")).resolve().parent / "config.yaml"
    if not config_path.is_file():
        raise RuntimeError(f"RapidOCR config not found: {config_path}")
    config = config_path.read_text(encoding="utf-8")
    setting = f"model_root_dir: {json.dumps(str(model_dir))}"
    config = config.replace("model_root_dir: null", setting, 1)
    if config == config_path.read_text(encoding="utf-8"):
        raise RuntimeError("RapidOCR config has no model_root_dir setting")

    temporary = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", suffix=".yaml", delete=False
    )
    try:
        temporary.write(config)
        temporary.close()
        download_models(temporary.name)
    finally:
        Path(temporary.name).unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--model-dir",
        type=Path,
        help="directory for the three ONNX files (defaults to RapidOCR/models)",
    )
    args = parser.parse_args()

    try:
        import rapidocr
    except ImportError as exc:
        raise SystemExit(
            "Install the optional local OCR dependencies first: rapidocr, "
            "pypdfium2, numpy, and onnxruntime."
        ) from exc

    from accounting import local_ocr

    model_dir = (
        args.model_dir.expanduser().resolve()
        if args.model_dir is not None
        else local_ocr._model_dir(rapidocr)
    )
    model_dir.mkdir(parents=True, exist_ok=True)
    _download(rapidocr, model_dir)

    # Construction performs a real ONNX load and is therefore a useful install
    # time check.  The temporary environment value is process-local.
    old_model_dir = os.environ.get(local_ocr.MODEL_DIR_ENV)
    os.environ[local_ocr.MODEL_DIR_ENV] = str(model_dir)
    try:
        local_ocr._get_engine()
    finally:
        if old_model_dir is None:
            os.environ.pop(local_ocr.MODEL_DIR_ENV, None)
        else:
            os.environ[local_ocr.MODEL_DIR_ENV] = old_model_dir
    print(f"Local OCR models ready in {model_dir}")


if __name__ == "__main__":
    main()
