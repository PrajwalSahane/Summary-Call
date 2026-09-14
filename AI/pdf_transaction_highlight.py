"""
Locate approximate PDF regions for a bank transaction row using PyMuPDF text search.

Coordinates are normalized to the page mediabox (origin top-left, 0..1) for browser overlay.
"""

from __future__ import annotations

import re

import fitz


def _money_strings(amount: float | int | None) -> list[str]:
    if amount is None:
        return []
    try:
        a = float(amount)
    except (TypeError, ValueError):
        return []
    out: list[str] = []
    for fmt in (f"{a:,.2f}", f"{a:.2f}", f"{a:.0f}"):
        s = fmt.strip()
        if s and s not in out:
            out.append(s)
    if abs(a - round(a)) < 1e-6:
        s2 = f"{int(round(a)):,}"
        if s2 not in out:
            out.append(s2)
    return out[:6]


def _narration_queries(narration: str, max_queries: int = 10) -> list[str]:
    s = re.sub(r"\s+", " ", (narration or "").strip())
    if not s:
        return []
    toks = re.findall(r"[A-Za-z0-9][A-Za-z0-9@./\-]{5,}", s)
    toks = sorted(set(toks), key=len, reverse=True)
    # Prefer distinctive tokens; also try a medium prefix for continuity
    queries: list[str] = []
    for t in toks:
        if t not in queries:
            queries.append(t)
        if len(queries) >= max_queries:
            break
    for n in (48, 32, 24):
        if len(s) >= n:
            chunk = s[:n].strip()
            if len(chunk) >= 12 and chunk not in queries:
                queries.append(chunk)
            break
    return queries[:max_queries]


def _cluster_row_rect(rects: list[fitz.Rect], y_tol: float = 8.0) -> fitz.Rect | None:
    """Keep hits that sit on one horizontal band (one statement row)."""
    if not rects:
        return None
    rects = list(rects)
    best: list[fitz.Rect] = []
    for seed in rects:
        cy = (seed.y0 + seed.y1) / 2
        cluster = [r for r in rects if abs((r.y0 + r.y1) / 2 - cy) <= y_tol]
        if len(cluster) > len(best):
            best = cluster
    if not best:
        best = rects[:4]
    u = best[0]
    for r in best[1:]:
        u |= r
    return u


def find_highlight_rects_normalized(
    pdf_path: str,
    page_1based: int,
    narration: str,
    tx_date: str | None,
    amount: float | int | None,
    *,
    max_hits: int = 24,
) -> list[dict[str, float]]:
    """
    Return 0..1 normalized rectangles (``x``, ``y``, ``w``, ``h``) for overlay on a rendered page.
    Usually a single merged band when search finds the row.
    """
    doc = fitz.open(pdf_path)
    try:
        n = doc.page_count
        if n <= 0 or page_1based < 1 or page_1based > n:
            return []
        page = doc[page_1based - 1]
        pr = page.rect
        pw, ph = float(pr.width), float(pr.height)
        if pw <= 0 or ph <= 0:
            return []

        hits: list[fitz.Rect] = []
        seen: set[tuple[float, float, float, float]] = set()

        def add_query(q: str) -> None:
            nonlocal hits
            q = (q or "").strip()
            if len(q) < 4:
                return
            try:
                found = page.search_for(q, quads=False)
            except (RuntimeError, ValueError):
                return
            for h in found[:6]:
                r = fitz.Rect(h)
                key = (round(r.x0, 2), round(r.y0, 2), round(r.x1, 2), round(r.y1, 2))
                if key in seen:
                    continue
                seen.add(key)
                hits.append(r)
                if len(hits) >= max_hits:
                    return

        for q in _narration_queries(narration):
            add_query(q)
            if len(hits) >= max_hits:
                break
        td = (tx_date or "").strip()
        if td and len(td) >= 6:
            add_query(td)
        for ms in _money_strings(amount):
            add_query(ms)

        row = _cluster_row_rect(hits)
        if row is None:
            return []

        pad_x = min(6.0, pw * 0.01)
        pad_y = min(4.0, ph * 0.008)
        row = fitz.Rect(
            max(pr.x0, row.x0 - pad_x),
            max(pr.y0, row.y0 - pad_y),
            min(pr.x1, row.x1 + pad_x),
            min(pr.y1, row.y1 + pad_y),
        )

        def norm(r: fitz.Rect) -> dict[str, float]:
            return {
                "x": max(0.0, min(1.0, (r.x0 - pr.x0) / pw)),
                "y": max(0.0, min(1.0, (r.y0 - pr.y0) / ph)),
                "w": max(0.0, min(1.0, r.width / pw)),
                "h": max(0.0, min(1.0, r.height / ph)),
            }

        return [norm(row)]
    finally:
        doc.close()
