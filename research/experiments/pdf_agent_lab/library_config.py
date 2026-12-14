"""Lab-only, executable pdfplumber settings; no implicit reader fallback.

This tests the library/configuration interface, not novel semantic parsing.
The shared assembler still owns dates, money, continuation and source validation.
"""
from unittest.mock import patch
from accounting.statement_layout import table_layouts
from accounting.statement_config import LibraryConfig, SYSTEM, default_config  # noqa: F401


def extract_configured(pdf, raw):
    from accounting.local_statement import extract_local_statement
    config = LibraryConfig.model_validate(raw)
    settings = config.table_settings.model_dump()
    observed = []

    def layouts(page, words, strategy, scanned, library_config=None):
        if scanned:
            raise ValueError('library_config_requires_digital_pdf')
        found, tables = table_layouts(page, settings)
        for layout in found:
            layout['borderless'] = config.row_boundaries == 'date_anchors'
        observed.append({'page': len(observed) + 1, 'tables': len(tables),
                         'layouts': [{'columns': v['columns'], 'mode': v['mode'],
                                      'top': v['top'], 'bottom': v['bottom'],
                                      'row_cells': len(v['row_bounds'])} for v in found]})
        return found, tables

    # The disposable worker is single-threaded. The patch is scoped to this run
    # and never changes the application's production extraction implementation.
    with patch('accounting.local_statement._page_layouts', side_effect=layouts):
        candidate = extract_local_statement(pdf.path, strategy='existing')
    return {'configuration': config.model_dump(), 'candidate': candidate,
            'applied_pages': observed, 'implicit_reader_fallback': False}


def inspection_packet(pdf):
    """Bounded raw inspection, independent of production preflight and hint binding."""
    import io
    import fitz
    import pdfplumber
    from accounting.statement_layout import heading

    pages, crops = [], []
    numbers = sorted({1, min(2, len(pdf.doc)), len(pdf.doc)})
    with fitz.open(stream=pdf.doc.tobytes(), filetype='pdf') as copy:
        for page in copy:
            page.set_rotation(0)
        with pdfplumber.open(io.BytesIO(copy.tobytes())) as document:
            for number in numbers:
                page = document.pages[number - 1]
                probes = []
                crop_top = None
                for strategy in ('lines', 'text'):
                    tables = page.find_tables({'vertical_strategy': strategy, 'horizontal_strategy': strategy})
                    for table in tables[:5]:
                        rows = table.extract()
                        # Preserve headings and subsequent rows, not a pre-classified cell map.
                        start = next((i for i, row in enumerate(rows) if sum(heading(c) is not None for c in row) >= 3), 0)
                        boxes = [list(row.bbox) for row in table.rows[start:start + 4]]
                        probes.append({'strategy': strategy, 'bbox': list(table.bbox),
                                       'rows': rows[start:start + 4], 'row_boxes': boxes,
                                       'cell_boxes': table.rows[start].cells if rows else []})
                        if rows and crop_top is None:
                            crop_top = boxes[0][1] - (pdf.page(number).cropbox.y0 - pdf.page(number).mediabox.y0)
                dim = pdf.dimensions(number)
                top = max(0, (crop_top or 0) - 12)
                bottom = min(dim['height'], top + 210)
                bbox = [0, top, dim['width'], bottom]
                crops.append(pdf.render(number, bbox=bbox, grid=True))
                pages.append({'page': number, 'dimensions': dim, 'probes': probes,
                              'raw_words': pdf.read_region(number, bbox=bbox, limit=180)})
    return {'packet': {'source_sha256': pdf.sha, 'page_count': len(pdf.doc), 'sampled_pages': pages,
                       'scope': 'library configuration compatibility; not unseen-format coverage'},
            'crops': crops, 'schema': LibraryConfig.model_json_schema()}
