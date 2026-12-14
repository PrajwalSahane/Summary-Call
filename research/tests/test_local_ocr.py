from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

from accounting import local_ocr


class _Bitmap:
    def __init__(self):
        self.closed = False

    def to_numpy(self):
        return [[0] * 180 for _ in range(360)]

    def close(self):
        self.closed = True


class _Page:
    def __init__(self):
        self.closed = False
        self.bitmap = _Bitmap()
        self.rendered = False

    def get_size(self):
        return 72, 144

    def render(self, *, scale):
        assert scale == pytest.approx(2.5)
        self.rendered = True
        return self.bitmap

    def close(self):
        self.closed = True


class _Document:
    instances = []

    def __init__(self, path):
        self.path = path
        self.closed = False
        self.page = _Page()
        self.__class__.instances.append(self)

    def get_page(self, index):
        assert index == 0
        return self.page

    def close(self):
        self.closed = True


class _Engine:
    instances = []

    def __init__(self, *, params):
        self.params = params
        self.__class__.instances.append(self)

    def __call__(self, image):
        assert len(image) == 360
        return types.SimpleNamespace(
            boxes=[[[25, 50], [75, 50], [75, 100], [25, 100]]],
            txts=["  ₹1,234  "],
            scores=[0.91],
        )


def _fake_stack(monkeypatch, model_dir: Path):
    model_dir.mkdir(parents=True, exist_ok=True)
    for filename in local_ocr._MODEL_FILES:
        (model_dir / filename).touch()
    rapidocr = types.ModuleType("rapidocr")
    rapidocr.__file__ = str(model_dir.parent / "__init__.py")
    rapidocr.RapidOCR = _Engine
    monkeypatch.setitem(sys.modules, "rapidocr", rapidocr)
    fake_numpy = types.SimpleNamespace(asarray=lambda image: image)
    fake_pdfium = types.SimpleNamespace(PdfDocument=_Document)
    monkeypatch.setattr(
        local_ocr, "_load_dependencies", lambda: (fake_pdfium, fake_numpy, _Engine)
    )


def test_ocr_words_scales_boxes_and_closes_pdf_handles(monkeypatch, tmp_path):
    local_ocr._ENGINE = None
    _Document.instances.clear()
    _Engine.instances.clear()
    _fake_stack(monkeypatch, tmp_path / "rapidocr" / "models")

    result = local_ocr.ocr_words("statement.pdf", 0)

    assert result["width"] == 72.0
    assert result["height"] == 144.0
    assert result["words"] == [
        {
            "x0": 10.0,
            "top": 20.0,
            "x1": 30.0,
            "bottom": 40.0,
            "text": "₹1,234",
            "confidence": 0.91,
        }
    ]
    document = _Document.instances[0]
    assert document.closed is True
    assert document.page.closed is True
    assert document.page.bitmap.closed is True
    assert len(_Engine.instances) == 1
    params = _Engine.instances[0].params
    assert params["EngineConfig.onnxruntime.intra_op_num_threads"] == 2
    assert params["EngineConfig.onnxruntime.inter_op_num_threads"] == 2
    assert params["Det.model_path"].endswith("PP-OCRv6_det_small.onnx")


def test_missing_models_fail_before_engine_construction(monkeypatch, tmp_path):
    local_ocr._ENGINE = None
    _Engine.instances.clear()
    rapidocr = types.ModuleType("rapidocr")
    rapidocr.__file__ = str(tmp_path / "rapidocr" / "__init__.py")
    monkeypatch.setitem(sys.modules, "rapidocr", rapidocr)
    monkeypatch.setattr(
        local_ocr,
        "_load_dependencies",
        lambda: (object(), object(), _Engine),
    )

    with pytest.raises(local_ocr.LocalOCRUnavailableError, match="model files are missing"):
        local_ocr._get_engine()
    assert not _Engine.instances


def test_render_bound_is_checked_before_allocating_bitmap():
    class HugePage:
        def get_size(self):
            return 100_000, 100_000

        def render(self, **kwargs):
            raise AssertionError("render must not be called for oversized pages")

    with pytest.raises(local_ocr.LocalOCRResourceLimitError):
        local_ocr._bounded_render(HugePage())


@pytest.mark.parametrize(
    "result",
    [
        types.SimpleNamespace(
            boxes=[[[1, 1], [2, 1], [2, 2], [1, 2]]],
            txts=[],
            scores=[0.9],
        ),
        types.SimpleNamespace(
            boxes=[[[1, 1], [2, 1], [2, 2], [1, 2]]],
            txts=["word"],
            scores=[float("nan")],
        ),
        types.SimpleNamespace(
            boxes=[[[1, 1], [2, 1], [2, 2]]],
            txts=["word"],
            scores=[0.9],
        ),
        types.SimpleNamespace(
            boxes=[[[-5, 1], [2, 1], [2, 2], [-5, 2]]],
            txts=["word"],
            scores=[0.9],
        ),
        types.SimpleNamespace(
            boxes=[[[1, 1], [1, 1], [1, 2], [1, 2]]],
            txts=["word"],
            scores=[0.9],
        ),
    ],
)
def test_malformed_ocr_rows_fail_closed(result):
    with pytest.raises(local_ocr.LocalOCRError):
        local_ocr._words_from_result(result, 72, 144, 180, 360)
