"""Small, offline OCR adapter for scanned statement pages.

The optional OCR stack is imported only when this module is used.  Model files
are checked before RapidOCR is constructed because RapidOCR otherwise downloads
missing default models as a side effect of construction.
"""

from __future__ import annotations

import importlib
import math
import os
import threading
from pathlib import Path
from typing import Any


class LocalOCRError(RuntimeError):
    """Base error for local OCR setup or inference failures."""


class LocalOCRUnavailableError(LocalOCRError):
    """Optional OCR dependencies or preinstalled model files are unavailable."""


class LocalOCRResourceLimitError(LocalOCRError):
    """A PDF page is too large to render within the OCR memory bound."""


# RapidOCR's benchmark configuration renders at 180 DPI (2.5 pixels per PDF
# point).  These caps reject pathological pages before pypdfium2 allocates an
# image buffer.
OCR_DPI = 180
MAX_RENDER_SIDE_PIXELS = 10_000
MAX_RENDER_PIXELS = 50_000_000
OFF_PAGE_TOLERANCE_PIXELS = 4.0
MODEL_DIR_ENV = "ACCOUNTING_LOCAL_OCR_MODEL_DIR"
_SCALE = OCR_DPI / 72.0
_MODEL_FILES = (
    "PP-OCRv6_det_small.onnx",
    "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
    "PP-OCRv6_rec_small.onnx",
)

_ENGINE: Any | None = None
_OCR_LOCK = threading.RLock()


def _load_dependencies() -> tuple[Any, Any, Any]:
    try:
        pdfium = importlib.import_module("pypdfium2")
        numpy = importlib.import_module("numpy")
        rapidocr = importlib.import_module("rapidocr")
        rapid_ocr = rapidocr.RapidOCR
    except (ImportError, ModuleNotFoundError, OSError) as exc:
        raise LocalOCRUnavailableError(
            "Local OCR requires optional packages pypdfium2, numpy, "
            "rapidocr, and onnxruntime."
        ) from exc
    return pdfium, numpy, rapid_ocr


def _model_dir(rapid_ocr_module: Any) -> Path:
    configured = os.environ.get(MODEL_DIR_ENV)
    if configured:
        return Path(configured).expanduser().resolve()
    package_path = getattr(rapid_ocr_module, "__file__", None)
    if package_path is None:
        # RapidOCR is normally a module, but this keeps fake modules in tests
        # and unusual import loaders from silently selecting a download path.
        raise LocalOCRUnavailableError("RapidOCR does not expose its package path")
    return Path(package_path).resolve().parent / "models"


def _model_paths(rapid_ocr_module: Any) -> dict[str, Path]:
    model_dir = _model_dir(rapid_ocr_module)
    paths = {name: model_dir / name for name in _MODEL_FILES}
    missing = [str(path) for path in paths.values() if not path.is_file()]
    if missing:
        raise LocalOCRUnavailableError(
            "Local OCR model files are missing; run scripts/prepare_local_ocr.py "
            f"before enabling OCR: {', '.join(missing)}"
        )
    return paths


def _get_engine() -> Any:
    global _ENGINE
    if _ENGINE is not None:
        return _ENGINE

    _, _, rapid_ocr = _load_dependencies()
    paths = _model_paths(importlib.import_module("rapidocr"))
    try:
        _ENGINE = rapid_ocr(
            params={
                "Global.model_root_dir": str(paths[_MODEL_FILES[0]].parent),
                "Det.model_path": str(paths["PP-OCRv6_det_small.onnx"]),
                "Cls.model_path": str(
                    paths["ch_ppocr_mobile_v2.0_cls_mobile.onnx"]
                ),
                "Rec.model_path": str(paths["PP-OCRv6_rec_small.onnx"]),
                "EngineConfig.onnxruntime.intra_op_num_threads": 2,
                "EngineConfig.onnxruntime.inter_op_num_threads": 2,
            }
        )
    except (ImportError, ModuleNotFoundError, OSError) as exc:
        raise LocalOCRUnavailableError(
            "Local OCR dependencies are installed incompletely; onnxruntime is required."
        ) from exc
    return _ENGINE


def _bounded_render(page: Any) -> tuple[Any, float, float, int, int]:
    page_width, page_height = (float(value) for value in page.get_size())
    if (
        not math.isfinite(page_width)
        or not math.isfinite(page_height)
        or page_width <= 0
        or page_height <= 0
    ):
        raise LocalOCRResourceLimitError("PDF page has invalid dimensions")
    pixel_width = max(1, math.ceil(page_width * _SCALE))
    pixel_height = max(1, math.ceil(page_height * _SCALE))
    if (
        pixel_width > MAX_RENDER_SIDE_PIXELS
        or pixel_height > MAX_RENDER_SIDE_PIXELS
        or pixel_width * pixel_height > MAX_RENDER_PIXELS
    ):
        raise LocalOCRResourceLimitError(
            "PDF page is too large for local OCR rendering "
            f"({pixel_width}x{pixel_height} pixels)."
        )
    bitmap = page.render(scale=_SCALE)
    return bitmap, page_width, page_height, pixel_width, pixel_height


def _words_from_result(
    result: Any,
    page_width: float,
    page_height: float,
    pixel_width: int,
    pixel_height: int,
) -> list[dict[str, Any]]:
    boxes = getattr(result, "boxes", None)
    texts = getattr(result, "txts", None)
    scores = getattr(result, "scores", None)
    if boxes is None and texts is None:
        if scores is not None and len(scores) != 0:
            raise LocalOCRError("RapidOCR returned confidence rows without text")
        return []
    if boxes is None or texts is None:
        raise LocalOCRError("RapidOCR returned missing boxes or text rows")
    if len(boxes) != len(texts):
        raise LocalOCRError("RapidOCR returned mismatched boxes and text rows")
    if scores is None:
        if len(boxes) > 0:
            raise LocalOCRError("RapidOCR returned no confidence scores")
        return []
    if len(scores) != len(boxes):
        raise LocalOCRError("RapidOCR returned mismatched boxes and confidence rows")

    words: list[dict[str, Any]] = []
    for index, raw_box in enumerate(boxes):
        text = texts[index]
        if not isinstance(text, str) or not text.strip():
            raise LocalOCRError("RapidOCR returned an invalid text row")
        try:
            points = list(raw_box)
            if len(points) != 4 or any(len(point) != 2 for point in points):
                raise LocalOCRError("RapidOCR returned a malformed box")
            x_values = [float(point[0]) for point in points]
            y_values = [float(point[1]) for point in points]
            confidence = float(scores[index])
        except (TypeError, ValueError, IndexError) as exc:
            raise LocalOCRError("RapidOCR returned a non-numeric result") from exc
        if not all(math.isfinite(value) for value in (*x_values, *y_values, confidence)):
            raise LocalOCRError("RapidOCR returned nonfinite coordinates or confidence")
        if not 0 <= confidence <= 1:
            raise LocalOCRError("RapidOCR returned invalid confidence")
        min_x, max_x = min(x_values), max(x_values)
        min_y, max_y = min(y_values), max(y_values)
        tolerance_x = OFF_PAGE_TOLERANCE_PIXELS
        tolerance_y = OFF_PAGE_TOLERANCE_PIXELS
        if (
            min_x < -tolerance_x
            or max_x > pixel_width + tolerance_x
            or min_y < -tolerance_y
            or max_y > pixel_height + tolerance_y
        ):
            raise LocalOCRError("RapidOCR returned a substantially off-page box")
        min_x = max(0.0, min(pixel_width, min_x))
        max_x = max(0.0, min(pixel_width, max_x))
        min_y = max(0.0, min(pixel_height, min_y))
        max_y = max(0.0, min(pixel_height, max_y))
        if max_x <= min_x or max_y <= min_y:
            raise LocalOCRError("RapidOCR returned a degenerate box")
        x0 = min_x * page_width / pixel_width
        x1 = max_x * page_width / pixel_width
        top = min_y * page_height / pixel_height
        bottom = max_y * page_height / pixel_height
        words.append(
            {
                "x0": x0,
                "top": top,
                "x1": x1,
                "bottom": bottom,
                "text": text.strip(),
                "confidence": confidence,
            }
        )
    return words


def ocr_words(pdf_path: str, page_index: int) -> dict[str, Any]:
    """OCR one zero-based PDF page and return PDF-point word rectangles."""
    if page_index < 0:
        raise ValueError("page_index must be non-negative")

    with _OCR_LOCK:
        pdfium, numpy, _ = _load_dependencies()
        engine = _get_engine()
        document = pdfium.PdfDocument(pdf_path)
        page = None
        bitmap = None
        try:
            page = document.get_page(page_index)
            bitmap, width, height, pixel_width, pixel_height = _bounded_render(page)
            image = bitmap.to_numpy()
            result = engine(numpy.asarray(image))
            pixel_width = int(getattr(bitmap, "width", pixel_width))
            pixel_height = int(getattr(bitmap, "height", pixel_height))
            words = _words_from_result(
                result, width, height, pixel_width, pixel_height
            )
            return {"width": width, "height": height, "words": words}
        finally:
            if bitmap is not None:
                bitmap.close()
            if page is not None:
                page.close()
            document.close()


__all__ = [
    "LocalOCRError",
    "LocalOCRUnavailableError",
    "LocalOCRResourceLimitError",
    "ocr_words",
]
