from pathlib import Path

from scripts.trial_statement_geometry import _owned_words, _rect, _ownership, _provenance_rect, adapter_versions


def _page(words):
    return {"width": 100, "height": 100, "words": words}


def test_coordinate_contract_normalizes_top_left_geometry():
    assert _rect(10, 20, 50, 60, 100, 100) == {"x0": .1, "y0": .2, "x1": .5, "y1": .6}


def test_coordinate_contract_rejects_out_of_page_or_reversed_geometry():
    import pytest
    with pytest.raises(ValueError):
        _rect(-1, 20, 50, 60, 100, 100)
    with pytest.raises(ValueError):
        _rect(10, 20, 110, 60, 100, 100)
    with pytest.raises(ValueError):
        _rect(10, 20, float('nan'), 60, 100, 100)


def test_cell_ownership_returns_native_ids_without_adapter_text():
    page = _page([{"id": "p1w0", "text": "Date", "x0": 10, "x1": 30, "top": 20, "bottom": 30},
                  {"id": "p1w1", "text": "Amount", "x0": 60, "x1": 90, "top": 20, "bottom": 30}])
    assert _owned_words({"x0": .0, "y0": .0, "x1": .5, "y1": .5}, page) == ["p1w0"]


def test_trial_manifest_and_versions_are_local_metadata():
    assert Path("scripts/geometry-trial/camelot/uv.lock").exists()
    assert "python" in adapter_versions()


def test_border_crossing_word_retains_ambiguous_ownership():
    page = _page([{'id': 'p1w0', 'text': '100.00', 'x0': 45, 'x1': 60, 'top': 20, 'bottom': 30}])
    result = _ownership({'x0': 0, 'y0': 0, 'x1': .5, 'y1': .5}, page)
    assert result['word_ids'] == [] and result['ambiguous_word_ids'] == ['p1w0']


def test_docling_bottom_left_coordinates_use_named_bbox_fields():
    from types import SimpleNamespace
    box = SimpleNamespace(l=10, t=80, r=50, b=40, coord_origin='BOTTOMLEFT')
    table = SimpleNamespace(prov=[SimpleNamespace(page_no=2, bbox=box)])
    assert _provenance_rect(table, 100) == (2, 10, 20, 50, 60)


def test_model_verification_rejects_same_length_tampering(tmp_path, monkeypatch):
    import hashlib
    import json
    import pytest
    from scripts import prepare_geometry_models as models

    weight = tmp_path / 'publisher--model' / 'weights.bin'
    weight.parent.mkdir()
    weight.write_bytes(b'valid')
    pins = tmp_path / 'pins.json'
    pins.write_text(json.dumps({'models': [{'repo': 'publisher/model', 'files': [{
        'path': 'weights.bin', 'bytes': 5,
        'sha256': hashlib.sha256(b'valid').hexdigest(),
    }]}]}))
    monkeypatch.setattr(models, 'DIRECTORY', tmp_path)
    monkeypatch.setattr(models, 'PINS', pins)
    models.verify()
    weight.write_bytes(b'wrong')
    with pytest.raises(ValueError, match='checksum mismatch'):
        models.verify()
    weight.unlink()
    with pytest.raises(ValueError, match='Missing or incomplete'):
        models.verify()
