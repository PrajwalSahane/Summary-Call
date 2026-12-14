"""Bounded offline geometry comparison for native bank-statement PDFs.

The trial never performs OCR, calls a service, or accepts text from an adapter.
Adapters may return rectangles and cell boundaries only. Every reported word is
selected from :func:`accounting.statement_hints.read_evidence` and is identified
by its native ``p{page}w{index}`` ID.

Coordinate contract
-------------------
All rectangles are page-local, top-left origin, and normalized to ``[0, 1]``
against the unrotated PyMuPDF page width/height. ``rect`` is ``x0, y0, x1, y1``
with half-open containment for ownership. ``cells`` are ordered top-to-bottom,
then left-to-right; ``word_ids`` contain native IDs whose word center falls in a
cell. Border intersections are reported separately as ambiguous ownership.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
from pathlib import Path
import signal
import socket
import sys
import time
import resource
import math
import multiprocessing
import tempfile
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

TRIAL_DIR = ROOT / "var" / "geometry-trial"
MANIFEST = ROOT / "scripts" / "fixtures" / "statement_corpus_manifest.json"
ENGINES = ("camelot-network", "camelot-hybrid", "docling-tableformer")


def _rect(x0: float, y0: float, x1: float, y1: float, width: float, height: float) -> dict[str, float]:
    if not all(math.isfinite(v) for v in (x0, y0, x1, y1, width, height)) or width <= 0 or height <= 0:
        raise ValueError("non-finite adapter rectangle")
    if not all(map(lambda value: 0 <= value, (x0, y0))) or x1 <= x0 or y1 <= y0:
        raise ValueError("invalid adapter rectangle")
    if x1 > width or y1 > height:
        raise ValueError("adapter rectangle outside page")
    return {"x0": x0 / width, "y0": y0 / height, "x1": x1 / width, "y1": y1 / height}


def _area(rect: dict[str, float]) -> float:
    return max(0.0, rect["x1"] - rect["x0"]) * max(0.0, rect["y1"] - rect["y0"])


def _overlap(a: dict[str, float], b: dict[str, float]) -> float:
    return max(0.0, min(a["x1"], b["x1"]) - max(a["x0"], b["x0"])) * max(
        0.0, min(a["y1"], b["y1"]) - max(a["y0"], b["y0"]))


def _word_rect(word: dict[str, Any], page: dict[str, Any]) -> dict[str, float]:
    return _rect(word["x0"], word["top"], word["x1"], word["bottom"], page["width"], page["height"])


def _ownership(cell: dict[str, float], page: dict[str, Any]) -> dict[str, list[str]]:
    words = page["words"]
    centered = []
    intersecting = []
    for word in words:
        rect = _word_rect(word, page)
        cx, cy = (rect["x0"] + rect["x1"]) / 2, (rect["y0"] + rect["y1"]) / 2
        if cell["x0"] <= cx < cell["x1"] and cell["y0"] <= cy < cell["y1"]:
            centered.append(word["id"])
        elif _overlap(cell, rect) > 0:
            intersecting.append(word["id"])
    return {"word_ids": centered, "ambiguous_word_ids": intersecting,
            "missing": ["cell_has_no_centered_native_word"] if not centered else []}


def _owned_words(cell: dict[str, float], page: dict[str, Any]) -> list[str]:
    """Compatibility helper used by focused tests; trial output keeps status too."""
    return _ownership(cell, page)["word_ids"]


def _table(page_number: int, bbox: tuple[float, float, float, float], page: dict[str, Any], cells: list[tuple[float, float, float, float]], engine: str) -> dict[str, Any]:
    # Camelot and Docling adapters hand in top-left PDF coordinates here.
    x0, y0, x1, y1 = bbox
    table_rect = _rect(x0, y0, x1, y1, page["width"], page["height"])
    output = []
    for cx0, cy0, cx1, cy1 in cells:
        cell = _rect(cx0, cy0, cx1, cy1, page["width"], page["height"])
        output.append({"rect": cell, **_ownership(cell, page)})
    output.sort(key=lambda item: (item["rect"]["y0"], item["rect"]["x0"]))
    return {"page": page_number, "engine": engine, "rect": table_rect,
            "cells": output,
            "native_word_count": len(page["words"])}


def _camelot(path: Path, evidence: dict[str, Any], engine: str) -> list[dict[str, Any]]:
    camelot = importlib.import_module("camelot")
    flavor = engine.removeprefix("camelot-")
    tables = camelot.read_pdf(str(path), pages="all", flavor=flavor, suppress_stdout=True)
    result = []
    for table in tables:
        page_number = int(table.page)
        page = evidence["pages"][page_number - 1]
        x0, y0_bottom, x1, y1_bottom = map(float, table._bbox)
        y0, y1 = page["height"] - y1_bottom, page["height"] - y0_bottom
        cells = []
        for row in table.cells:
            for cell in row:
                if cell is not None:
                    cx0, cy0_bottom, cx1, cy1_bottom = map(float, (cell.x1, cell.y1, cell.x2, cell.y2))
                    cells.append((cx0, page["height"] - cy1_bottom, cx1, page["height"] - cy0_bottom))
        result.append(_table(page_number, (x0, y0, x1, y1), page, cells, engine))
    return result


def _provenance_rect(item: Any, page_height: float | None = None) -> tuple[int, float, float, float, float] | None:
    prov = getattr(item, "prov", None) or []
    for entry in prov:
        page = getattr(entry, "page_no", None)
        bbox = getattr(entry, "bbox", None)
        if page is not None and bbox is not None:
            values = tuple(float(getattr(bbox, name)) for name in ("l", "t", "r", "b"))
            if len(values) != 4:
                continue
            # Docling provenance is commonly bottom-left. Its enum is kept
            # deliberately optional so the trial remains compatible across
            # Docling minor releases.
            origin = str(getattr(bbox, "coord_origin", "" )).lower()
            if page_height and "bottom" in origin:
                values = (values[0], page_height - values[1], values[2], page_height - values[3])
            return int(page), *values
    return None


def _docling(path: Path, evidence: dict[str, Any]) -> list[dict[str, Any]]:
    docling = importlib.import_module("docling.document_converter")
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions, TableFormerMode
    from docling.datamodel.accelerator_options import AcceleratorOptions, AcceleratorDevice
    from docling.document_converter import PdfFormatOption

    options = PdfPipelineOptions(do_ocr=False, do_table_structure=True, enable_remote_services=False,
                                 do_picture_description=False, do_picture_classification=False,
                                 do_code_enrichment=False, do_formula_enrichment=False,
                                 artifacts_path=TRIAL_DIR / 'docling-models',
                                 accelerator_options=AcceleratorOptions(num_threads=4, device=AcceleratorDevice.CPU))
    options.table_structure_options.do_cell_matching = True
    options.table_structure_options.mode = TableFormerMode.ACCURATE
    converter = docling.DocumentConverter(format_options={
        InputFormat.PDF: PdfFormatOption(pipeline_options=options),
    })
    document = converter.convert(str(path)).document
    result = []
    for table in getattr(document, "tables", []) or []:
        provenance = _provenance_rect(table)
        if not provenance:
            continue
        page_number = provenance[0]
        page = evidence["pages"][page_number - 1]
        # Re-read with page height to normalize bottom-left provenance.
        provenance = _provenance_rect(table, page["height"])
        if not provenance:
            continue
        page_number, x0, y0, x1, y1 = provenance
        page = evidence["pages"][page_number - 1]
        cells = []
        data = getattr(table, "data", None)
        for cell in getattr(data, "table_cells", []) or []:
            bbox = getattr(cell, "bbox", None)
            prov = getattr(cell, "prov", []) or []
            cell_page = getattr(prov[0], "page_no", page_number) if prov else page_number
            if bbox is None or cell_page != page_number:
                continue
            values = tuple(float(getattr(bbox, name)) for name in ("l", "t", "r", "b"))
            if len(values) == 4:
                if "bottom" in str(getattr(bbox, "coord_origin", "")).lower():
                    values = (values[0], page["height"] - values[1], values[2], page["height"] - values[3])
                cells.append(values)
        result.append(_table(page_number, (x0, y0, x1, y1), page, cells, "docling-tableformer"))
    return result


def adapter_versions() -> dict[str, str]:
    result = {"python": sys.version.split()[0], "trial": "1"}
    for name in ENGINES:
        package = "camelot-py" if name.startswith("camelot") else "docling"
        try:
            result[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            result[package] = "missing"
    return result


def _geometry_child(path, engine, evidence, output):
    block_external_network()
    Path(output).write_text(json.dumps(run_one(Path(path), engine, evidence)))


def run_bounded(path, engine, evidence=None):
    """A native extension cannot hold a request past its process deadline."""
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix='statement-geometry-') as directory:
        output = Path(directory) / 'result.json'
        child = multiprocessing.get_context('spawn').Process(
            target=_geometry_child, args=(str(path), engine, evidence, str(output)))
        child.start()
        child.join(60)
        if child.is_alive():
            child.kill()
            child.join()
            error = 'geometry_hard_timeout'
        elif output.exists():
            result = json.loads(output.read_text())
            result['process_elapsed_ms'] = round((time.monotonic() - started) * 1000, 2)
            return result
        else:
            error = f'geometry_worker_exit_{child.exitcode}'
    return {'path': str(path), 'engine': engine, 'sha256': (evidence or {}).get('source_sha256'),
            'versions': adapter_versions(), 'elapsed_ms': round((time.monotonic() - started) * 1000, 2),
            'tables': [], 'error': error}


def block_external_network():
    connect, connect_ex = socket.socket.connect, socket.socket.connect_ex
    def check(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            raise RuntimeError('offline geometry trial forbids network')
    def blocked(sock, address):
        check(sock, address)
        return connect(sock, address)
    def blocked_ex(sock, address):
        check(sock, address)
        return connect_ex(sock, address)
    socket.socket.connect = blocked
    socket.socket.connect_ex = blocked_ex


def run_one(path: Path, engine: str, supplied_evidence: dict[str, Any] | None = None) -> dict[str, Any]:
    started = time.monotonic()
    evidence = supplied_evidence
    preflight_error = None
    def extract():
        return _camelot(path, evidence, engine) if engine.startswith("camelot") else _docling(path, evidence)
    try:
        if evidence is not None and evidence.get('_error'):
            raise ValueError(evidence['_error'])
        if evidence is None:
            from accounting.statement_hints import read_evidence
            evidence = read_evidence(path)
        signal.signal(signal.SIGALRM, lambda *_: (_ for _ in ()).throw(TimeoutError("adapter timeout")))
        signal.setitimer(signal.ITIMER_REAL, 60)
        tables = extract()
        error = None
    except Exception as exc:  # adapter failures are recorded per document
        tables, error = [], f"{type(exc).__name__}: {exc}"
        if evidence is None:
            preflight_error = error
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    return {"path": str(path), "sha256": evidence.get("source_sha256") if evidence else None, "engine": engine,
            "versions": adapter_versions(), "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
            "child_rss_kb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            "tables": tables, "error": preflight_error or error}


def records(manifest: Path, limit: int | None = None) -> list[dict[str, Any]]:
    payload = json.loads(manifest.read_text())
    result = []
    for item in payload.get("records", []):
        path = Path(item["path"])
        if not path.is_absolute():
            path = (manifest.parent / path).resolve()
        result.append({**item, "path": path})
        if limit is not None and len(result) >= limit:
            break
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=MANIFEST)
    parser.add_argument("--engine", choices=ENGINES, default=None, help="default: both")
    parser.add_argument("--id", action="append")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--output", type=Path, default=TRIAL_DIR / "results.jsonl")
    parser.add_argument("--evidence", type=Path, help="JSON map of record id/path to native evidence")
    args = parser.parse_args()
    block_external_network()
    if args.engine == 'docling-tableformer' or args.engine is None:
        from scripts.prepare_geometry_models import verify
        verify()
    selected = records(args.manifest, args.limit)
    if args.id:
        selected = [item for item in selected if item.get("id") in args.id]
    engines = (args.engine,) if args.engine else ENGINES
    evidence_payload = json.loads(args.evidence.read_text()) if args.evidence else {}
    if args.evidence and "pages" in evidence_payload:
        evidence_payload = {str(selected[0]["id"]): evidence_payload} if len(selected) == 1 else {}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x") as stream:
        for item in selected:
            evidence = evidence_payload.get(item.get("id")) or evidence_payload.get(str(item["path"]))
            try:
                with item['path'].open('rb') as source:
                    digest = hashlib.file_digest(source, 'sha256').hexdigest()
                if item.get('sha256') != digest:
                    raise ValueError('geometry_source_checksum_mismatch')
                if evidence and not evidence.get('_error') and evidence.get('source_sha256') != digest:
                    raise ValueError('geometry_stale_native_evidence')
            except (OSError, ValueError) as exc:
                evidence = {'_error': str(exc)}
            for engine in engines:
                stream.write(json.dumps({"id": item.get("id"), **run_bounded(item["path"], engine, evidence)}) + "\n")
                stream.flush()


if __name__ == "__main__":
    main()
