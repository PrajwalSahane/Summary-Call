"""Raster content cannot disappear merely because the native rows reconcile."""
import fitz
import json
import pytest

from accounting.local_statement import extract_local_statement
from test_local_strategies import _statement


def with_image(tmp_path, *, background=False, raster_rows=False):
    original = _statement(tmp_path / 'native.pdf')
    path = tmp_path / 'with-image.pdf'
    with fitz.open(original) as document, fitz.open() as raster:
        picture = raster.new_page(width=580, height=170)
        picture.draw_rect(picture.rect, color=None, fill=(1, 1, 1))
        if raster_rows:
            picture.insert_text((10, 30), '03/04/2026 Hidden debit      20.00       930.00')
            picture.insert_text((10, 70), '03/04/2026 Hidden credit     20.00       950.00')
        rectangle = fitz.Rect(20, 400, 600, 570) if raster_rows else document[0].rect
        document[0].insert_image(rectangle, pixmap=picture.get_pixmap(), overlay=not background, keep_proportion=False)
        document.save(path)
    return path


@pytest.mark.parametrize('rotation', [0, 90, 180, 270])
def test_uniform_background_is_safe_only_behind_visible_native_rows(tmp_path, rotation):
    source = with_image(tmp_path, background=True)
    path = tmp_path / 'rotated.pdf'
    with fitz.open(source) as document:
        document[0].set_rotation(rotation)
        document.save(path)
    result = extract_local_statement(path)
    assert result['accepted'], result['reasons']
    assert len(result['transactions']) == 2


def test_small_raster_transactions_below_native_table_cannot_be_omitted(tmp_path):
    result = extract_local_statement(with_image(tmp_path, raster_rows=True))
    assert not result['accepted'] and 'needs_ocr' in result['reasons']


def test_opaque_image_painted_over_native_text_is_not_readable_evidence(tmp_path):
    result = extract_local_statement(with_image(tmp_path))
    assert not result['accepted'] and 'needs_ocr' in result['reasons']


@pytest.mark.parametrize('explicit_end', [False, True])
def test_raster_footer_requires_an_explicit_end_boundary(tmp_path, explicit_end):
    original = _statement(tmp_path / 'source.pdf')
    path = tmp_path / 'footer.pdf'
    with fitz.open(original) as document, fitz.open() as artwork:
        icon = artwork.new_page(width=40, height=40)
        icon.draw_circle((20, 20), 15, color=(0, .4, .7), fill=(0, .4, .7))
        if explicit_end:
            document[0].insert_text((25, 410), 'END OF STATEMENT')
        document[0].insert_image(fitz.Rect(25, 500, 55, 530), pixmap=icon.get_pixmap())
        document.save(path)
    result = extract_local_statement(path)
    if explicit_end:
        assert result['accepted'], result['reasons']
        assert len(result['transactions']) == 2
    else:
        assert not result['accepted'] and 'needs_ocr' in result['reasons']


def test_ignored_native_watermark_is_retained_in_the_trace(tmp_path):
    path = _statement(tmp_path / 'watermark.pdf')
    with fitz.open(path) as document:
        point = fitz.Point(180, 300)
        document[0].insert_text(point, 'WATERMARK', fontsize=36,
                                morph=(point, fitz.Matrix(25)), color=(.8, .8, .8), overlay=False)
        document.saveIncr()
    trace = tmp_path / 'trace'
    result = extract_local_statement(path, trace_dir=trace)
    assert result['accepted'], result['reasons']
    events = json.loads((trace / 'page-0001.jsonl').read_text())['events']
    ignored = [event for event in events if event['kind'] == 'ignored_overlay']
    assert len(ignored) == 1 and ignored[0]['text'] == 'WATERMARK'
