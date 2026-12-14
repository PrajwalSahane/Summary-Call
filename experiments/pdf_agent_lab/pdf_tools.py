"""Raw PDF inspection independent of application routing/preflight decisions.

Coordinates are unrotated, crop-relative PDF points. IDs are stable for a
particular source hash, extraction engine/version, page and word/character.
"""
import base64
from collections import defaultdict
import math
from pathlib import Path
import re

import fitz
import pdfplumber

from .common import file_hash

MAX_PAGES = 500
SUMMARY_PATTERN = re.compile(
    r'opening|closing|beginning|ending|balance\s*(?:b/?f|c/?f)|total|account|a/c|'
    r'holder|customer|branch|ifsc|currency|statement|period|bank', re.I)


class PDFTools:
    def __init__(self, path):
        self.path = Path(path)
        self.sha = file_hash(path)
        self.doc = fitz.open(path)
        if self.doc.needs_pass:
            self.doc.close()
            raise ValueError('encrypted_pdf')
        if not 0 < len(self.doc) <= MAX_PAGES:
            self.doc.close()
            raise ValueError('page_limit')
        self._words = {}
        self._chars = {}

    def close(self):
        self.doc.close()

    def page(self, page):
        if type(page) is not int or not 1 <= page <= len(self.doc):
            raise ValueError('invalid_page')
        return self.doc[page - 1]

    def words(self, page):
        native = self.page(page)
        if page not in self._words:
            self._words[page] = [
                {'id': f'p{page}w{i}', 'page': page, 'bbox': list(w[:4]),
                 'text': w[4], 'block': w[5], 'line': w[6], 'position': w[7]}
                for i, w in enumerate(native.get_text('words', sort=False))]
        return self._words[page]

    def chars(self, page):
        if page not in self._chars:
            chars = []
            for block in self.page(page).get_text('rawdict')['blocks']:
                for line in block.get('lines', []):
                    for span in line['spans']:
                        for char in span['chars']:
                            chars.append({'id': f'p{page}c{len(chars)}', 'page': page,
                                          'bbox': list(char['bbox']), 'text': char['c'],
                                          'font': span['font'], 'size': span['size'],
                                          'direction': list(line['dir'])})
            self._chars[page] = chars
        return self._chars[page]

    def dimensions(self, number):
        page = self.page(number)
        return {'page': number, 'width': page.cropbox.width, 'height': page.cropbox.height,
                'rotation': page.rotation, 'cropbox': list(page.cropbox), 'mediabox': list(page.mediabox),
                'rotation_matrix': list(page.rotation_matrix),
                'pdf_to_mupdf_matrix': list(page.transformation_matrix)}

    def inventory(self):
        pages = []
        for number in range(1, len(self.doc) + 1):
            page = self.page(number)
            words = self.words(number)
            pages.append({**self.dimensions(number), 'words': len(words),
                          'text_chars': sum(len(w['text']) for w in words),
                          'images': len(page.get_images()),
                          'fonts': sorted({font[3] for font in page.get_fonts()}),
                          'vector_paths': len(page.get_cdrawings())})
        text_pages = sum(p['text_chars'] >= 30 for p in pages)
        return {'sha256': self.sha, 'page_count': len(pages), 'pages': pages,
                'classification': 'digital' if text_pages == len(pages) else 'mixed' if text_pages else 'scanned'}

    def _box(self, page, bbox):
        dim = self.dimensions(page)
        if bbox is None:
            return fitz.Rect(0, 0, dim['width'], dim['height'])
        if not isinstance(bbox, list) or len(bbox) != 4 or any(
                type(v) not in (int, float) or not math.isfinite(v) for v in bbox):
            raise ValueError('invalid_bbox')
        rect = fitz.Rect(bbox)
        if rect.is_empty or not fitz.Rect(0, 0, dim['width'], dim['height']).contains(rect):
            raise ValueError('bbox_outside_page')
        return rect

    def read_region(self, page, bbox=None, engine='pymupdf', characters=False, offset=0, limit=250):
        rect = self._box(page, bbox)
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError('invalid_pagination')
        if engine == 'pymupdf':
            items = self.chars(page) if characters else self.words(page)
        elif engine == 'pdfplumber':
            # Remove rotation in memory so both readers expose the same coordinate space.
            with fitz.open(stream=self.doc.tobytes(), filetype='pdf') as copy:
                for p in copy:
                    p.set_rotation(0)
                import io
                with pdfplumber.open(io.BytesIO(copy.tobytes())) as document:
                    p = document.pages[page - 1]
                    native = self.page(page)
                    dx, dy = native.cropbox.x0 - native.mediabox.x0, native.cropbox.y0 - native.mediabox.y0
                    raw = p.chars if characters else p.extract_words()
                    items = [{'id': f'p{page}pl{"c" if characters else "w"}{i}', 'page': page,
                              'text': w['text'], 'bbox': [w['x0'] - dx, w['top'] - dy,
                                                        w['x1'] - dx, w['bottom'] - dy]}
                             for i, w in enumerate(raw)]
        else:
            raise ValueError('invalid_engine')
        selected = [w for w in items if rect.intersects(fitz.Rect(w['bbox']))]
        return {'items': selected[offset:offset + limit], 'total': len(selected),
                'next_offset': offset + limit if offset + limit < len(selected) else None,
                'coordinate_space': 'unrotated_crop_relative_points'}

    def lines(self, page):
        groups = defaultdict(list)
        for word in self.words(page):
            groups[word['block'], word['line']].append(word)
        return [{'page': page, 'text': ' '.join(w['text'] for w in words),
                 'word_ids': [w['id'] for w in words],
                 'bbox': [min(w['bbox'][0] for w in words), min(w['bbox'][1] for w in words),
                          max(w['bbox'][2] for w in words), max(w['bbox'][3] for w in words)]}
                for words in groups.values()]

    def search(self, text, offset=0, limit=40):
        if not isinstance(text, str) or not 1 <= len(text) <= 120:
            raise ValueError('invalid_search')
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('invalid_pagination')
        matches = [line for page in range(1, len(self.doc) + 1) for line in self.lines(page)
                   if text.casefold() in line['text'].casefold()]
        return {'items': matches[offset:offset + limit], 'total': len(matches),
                'next_offset': offset + limit if offset + limit < len(matches) else None}

    def tables(self, page, strategy='lines', vertical=None, horizontal=None):
        if strategy not in ('lines', 'lines_strict', 'text', 'explicit'):
            raise ValueError('invalid_table_strategy')
        import io
        with fitz.open(stream=self.doc.tobytes(), filetype='pdf') as copy:
            for p in copy:
                p.set_rotation(0)
            with pdfplumber.open(io.BytesIO(copy.tobytes())) as document:
                p = document.pages[page - 1]
                native = self.page(page)
                dx, dy = native.cropbox.x0 - native.mediabox.x0, native.cropbox.y0 - native.mediabox.y0
                settings = {'vertical_strategy': strategy, 'horizontal_strategy': strategy}
                for key, value, delta in [('vertical', vertical, dx), ('horizontal', horizontal, dy)]:
                    if value is not None:
                        if not isinstance(value, list) or len(value) > 1000 or any(
                                type(v) not in (int, float) or not math.isfinite(v) for v in value):
                            raise ValueError('invalid_explicit_lines')
                        settings[f'explicit_{key}_lines'] = [v + delta for v in value]
                finder = p.debug_tablefinder(settings)
                boxes = [[b[0] - dx, b[1] - dy, b[2] - dx, b[3] - dy] for b in finder.cells]
                return {'cells': boxes[:500], 'cell_count': len(boxes),
                        'edge_count': len(finder.edges), 'intersection_count': len(finder.intersections),
                        'tables': [[t.bbox[0] - dx, t.bbox[1] - dy, t.bbox[2] - dx, t.bbox[3] - dy]
                                   for t in finder.tables][:30],
                        'drawings': [{'bbox': list(d['rect']), 'type': d['type']}
                                     for d in native.get_cdrawings()[:150]]}

    def render(self, page, bbox=None, word_ids=None, grid=True, boxes=None):
        rect = self._box(page, bbox)
        word_ids = word_ids or []
        if not isinstance(word_ids, list) or len(word_ids) > 150:
            raise ValueError('too_many_overlay_words')
        boxes = boxes or []
        if not isinstance(boxes, list) or len(boxes) > 100:
            raise ValueError('invalid_overlay_boxes')
        boxes = [self._box(page, box) for box in boxes]
        with fitz.open(stream=self.doc.tobytes(), filetype='pdf') as copy:
            p = copy[page - 1]
            p.set_rotation(0)
            if grid:
                for x in range(int(rect.x0 // 50) * 50, int(rect.x1) + 1, 50):
                    p.draw_line((x, rect.y0), (x, rect.y1), color=(.75, .85, .9), width=.3)
                    p.insert_text((x + 1, rect.y0 + 9), str(x), fontsize=6, color=(0, .3, .6))
                for y in range(int(rect.y0 // 50) * 50, int(rect.y1) + 1, 50):
                    p.draw_line((rect.x0, y), (rect.x1, y), color=(.75, .85, .9), width=.3)
                    p.insert_text((rect.x0 + 1, y + 7), str(y), fontsize=6, color=(0, .3, .6))
            for word in self.words(page):
                if word['id'] in word_ids:
                    p.draw_rect(word['bbox'], color=(1, 0, 0), width=.6)
                    p.insert_text((word['bbox'][0], word['bbox'][1]), word['id'], fontsize=5, color=(1, 0, 0))
            for box in boxes:
                p.draw_rect(box, color=(0, .2, 1), width=1)
            scale = min(2, 1600 / max(rect.width, rect.height))
            png = p.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=rect, alpha=False).tobytes('png')
        return {'image_base64': base64.b64encode(png).decode(), 'page': page,
                'bbox': list(rect), 'scale': scale, 'sha256': self.sha}

    def transition(self, page):
        if page >= len(self.doc):
            raise ValueError('no_next_page')
        return {'tail': self.lines(page)[-15:], 'head': self.lines(page + 1)[:15]}

    def summary_evidence(self):
        anchors = []
        seen_labels = set()
        total_matches = 0
        for page in range(1, len(self.doc) + 1):
            # PDF content streams may list entire columns before the next column.
            # Summary context must follow visual rows, not that storage order.
            from accounting.statement_fields import lines as geometric_lines
            words = [{**w, 'x0': w['bbox'][0], 'top': w['bbox'][1],
                      'x1': w['bbox'][2], 'bottom': w['bbox'][3]} for w in self.words(page)]
            lines = [{'page': page, 'text': ' '.join(w['text'] for w in row),
                      'word_ids': [w['id'] for w in row],
                      'words': [{'id': w['id'], 'text': w['text']} for w in row],
                      'bbox': [min(w['x0'] for w in row), min(w['top'] for w in row),
                               max(w['x1'] for w in row), max(w['bottom'] for w in row)]}
                     for row in geometric_lines(words)]
            for index, line in enumerate(lines):
                if not SUMMARY_PATTERN.search(line['text']):
                    continue
                total_matches += 1
                normalized = ' '.join(line['text'].casefold().split())
                value_context = ''
                if not re.search(r'\d', normalized) and index + 1 < len(lines):
                    value_context = ' '.join(lines[index + 1]['text'].casefold().split())
                identity = (normalized, value_context)
                if identity in seen_labels:
                    continue
                seen_labels.add(identity)
                priority = 0 if re.search(r'opening|closing|beginning|ending|total', normalized) else 1
                anchors.append((priority, page, index, lines[max(0, index - 1):index + 3]))
        matches, seen = [], set()
        truncated = False
        # Repeated account headers must not push a unique middle-page summary out of the packet.
        for _, _, _, neighbors in sorted(anchors, key=lambda value: value[:3]):
            for neighbor in neighbors:
                key = (neighbor['page'], tuple(neighbor['word_ids']))
                if key in seen:
                    continue
                if len(matches) >= 100:
                    truncated = True
                    continue
                seen.add(key)
                matches.append(neighbor)
        return {'lines': matches, 'total_matches': total_matches, 'unique_labels': len(anchors),
                'truncated': truncated}
