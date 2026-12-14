"""
Per-page Markdown via OpenDataLoader-PDF (local Java). For digital PDFs with a text layer.

When using the library extraction path, we run a single ``convert`` with ``markdown,json``
so structured layout (blocks, tables, coordinates — model-dependent) is available for
downstream features without a second ODL invocation.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

import fitz
import opendataloader_pdf as odl

_PAGE_MARK_RE = re.compile(
    r"(?:^|[\r\n])---[\t ]*[\r\n]+[\t ]*<!-- page (\d+) -->[\t ]*[\r\n]+",
    re.MULTILINE,
)
_IMG_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")


def _strip_image_refs(text: str) -> str:
    text = _IMG_RE.sub("", text)
    text = re.sub(r"[\t ]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _split_markdown_pages(md: str) -> list[dict[str, Any]]:
    md = _strip_image_refs(md)
    parts = _PAGE_MARK_RE.split(md)
    pages: list[dict[str, Any]] = []
    preamble = parts[0].strip() if parts else ""

    i = 1
    while i + 1 < len(parts):
        page_num = int(parts[i])
        body = parts[i + 1]
        if page_num == 1 and preamble:
            body = f"{preamble}\n\n{body}".strip()
            preamble = ""
        pages.append({"page_number": page_num, "content": body.strip()})
        i += 2

    if preamble and not pages:
        pages.append({"page_number": 1, "content": preamble})

    return pages


def _run_odl_convert(pdf_path: str, work: Path, fmt: str) -> None:
    odl.convert(
        input_path=[pdf_path],
        output_dir=str(work),
        format=fmt,
        keep_line_breaks=True,
        reading_order="xycut",
        include_header_footer=True,
        markdown_page_separator="\n\n---\n\n<!-- page %page-number% -->\n\n",
    )


def _read_odl_markdown_pages(work: Path, base: str, n_pages: int) -> list[str]:
    md_path = work / f"{base}.md"
    if not md_path.is_file():
        matches = sorted(work.glob(f"{base}*.md"))
        if len(matches) == 1:
            md_path = matches[0]
        else:
            raise FileNotFoundError(
                f"OpenDataLoader did not write {base}.md under {work}; "
                f"found {[p.name for p in matches] or 'none'} in {work}"
            )

    text = md_path.read_text(encoding="utf-8", errors="replace")
    parts = _split_markdown_pages(text)
    by_num = {int(p["page_number"]): str(p.get("content") or "") for p in parts}
    out: list[str] = []
    for p in range(1, n_pages + 1):
        out.append(by_num.get(p, ""))
    if len(by_num) != n_pages:
        print(
            f"[library_pdf_markdown] Warning: ODL returned {len(by_num)} page segments, "
            f"PDF has {n_pages} pages — padding missing pages with empty markdown."
        )
    return out


def _read_odl_layout_json(work: Path, base: str) -> dict[str, Any] | None:
    jpath = work / f"{base}.json"
    if not jpath.is_file():
        matches = sorted(work.glob(f"{base}*.json"))
        if len(matches) == 1:
            jpath = matches[0]
        else:
            return None
    try:
        raw = jpath.read_text(encoding="utf-8", errors="replace")
        data = json.loads(raw)
        return data if isinstance(data, dict) else {"document": data}
    except (json.JSONDecodeError, OSError) as e:
        print(f"[library_pdf_markdown] Could not parse ODL JSON ({jpath.name}): {e}")
        return None


def extract_markdown_and_layout_via_library(pdf_path: str) -> tuple[list[str], dict[str, Any] | None]:
    """
    Single OpenDataLoader run: markdown for Gemini **and** JSON layout for later use
    (bounding regions / structure — depends on ODL version).

    Returns (per-page markdown strings, layout dict or None if JSON missing or failed).
    """
    pdf_path = str(Path(pdf_path).resolve())
    doc = fitz.open(pdf_path)
    n_pages = len(doc)
    doc.close()
    if n_pages <= 0:
        return [], None

    base = Path(pdf_path).stem
    work = Path(tempfile.mkdtemp(prefix="odl_stmt_"))
    layout: dict[str, Any] | None = None
    try:
        try:
            _run_odl_convert(pdf_path, work, "markdown,json")
        except Exception as e:
            print(f"[library_pdf_markdown] markdown,json convert failed ({e}); retrying markdown only.")
            shutil.rmtree(work, ignore_errors=True)
            work = Path(tempfile.mkdtemp(prefix="odl_stmt_"))
            _run_odl_convert(pdf_path, work, "markdown")

        out = _read_odl_markdown_pages(work, base, n_pages)
        layout = _read_odl_layout_json(work, base)
        if layout is not None:
            try:
                approx = len(json.dumps(layout, default=str))
            except TypeError:
                approx = 0
            print(f"[library_pdf_markdown] Captured ODL JSON layout (~{approx} bytes serialised)")
        return out, layout
    finally:
        shutil.rmtree(work, ignore_errors=True)

