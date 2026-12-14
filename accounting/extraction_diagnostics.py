"""Best-effort private evidence for PDF extraction investigations.

The bundle is deliberately independent of the import result.  A failure to
render, write a trace, or finish a viewer must never change the parser result.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
import fcntl
import sys

import html
import json
import logging
import os
from pathlib import Path
import re
import resource
import shutil
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from threading import Lock
import uuid

import fitz

from settings import get_settings
from accounting.storage import ensure_capacity, write_guard, StorageUnavailable

logger = logging.getLogger(__name__)

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")
_PURGE_LOCK = Lock()
_LAST_PURGE: dict[str, float] = {}


def _cfg(name: str, default):
    try:
        return getattr(get_settings(), name)
    except Exception:
        return default


def _root(root: str | os.PathLike | None = None) -> Path:
    value = Path(root) if root is not None else Path(_cfg("DOCS_DIR", "Docs")) / ".processing-diagnostics"
    if root is not None and value.name != ".processing-diagnostics":
        value = value / ".processing-diagnostics"
    return value


def _safe_name(value: object, fallback: str = "item") -> str:
    text = _SAFE_NAME.sub("_", str(value or "")).strip("._")
    return text[:120] or fallback


def _safe_status(value: object, fallback: str = "unknown") -> str:
    return _safe_name(value, fallback)[:64]


def _jsonable(value):
    if isinstance(value, Path):
        return value.name
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return str(value)


def _safe_dir(path: Path) -> bool:
    """Reject symlink components before any private evidence write."""
    current = path.anchor and Path(path.anchor) or Path(".")
    for part in path.parts[1:] if path.is_absolute() else path.parts:
        current = current / part
        if current.is_symlink():
            return False
    return True


def _mkdir(path: Path) -> bool:
    try:
        if not _safe_dir(path):
            return False
        root = _diagnostics_root(path)
        if root is not None:
            root.mkdir(parents=True, exist_ok=True, mode=0o700)
            with _root_lock(root):
                relative = path.relative_to(root)
                if len(relative.parts) >= 3:
                    bundle = root / relative.parts[0] / relative.parts[1]
                    if not _read_manifest(bundle):
                        return False
                path.mkdir(parents=True, exist_ok=True, mode=0o700)
        else:
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not _safe_dir(path):
            return False
        os.chmod(path, 0o700)
        return True
    except OSError:
        return False


@contextmanager
def _root_lock(root):
    if not _safe_dir(root):
        raise OSError('unsafe diagnostic directory')
    fd = os.open(root / '.usage.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'a+') as lock:
        os.fchmod(lock.fileno(), 0o600)
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def _write(path: Path, data: bytes | str) -> bool:
    if not path.parent.exists() or not _safe_dir(path.parent) or path.is_symlink():
        return False
    payload = data.encode("utf-8") if isinstance(data, str) else data
    root = _diagnostics_root(path)
    lock = None
    storage_lock = None
    try:
        if root is not None:
            lock_path = root / ".usage.lock"
            if not _safe_dir(root) or lock_path.is_symlink():
                return False
            lock = _root_lock(root)
            lock.__enter__()
            storage_lock = write_guard(root.parent)
            storage_lock.__enter__()
            # Allow small manifests to record an incomplete bundle after capture stops.
            ensure_capacity(root.parent, len(payload) + 65536, headroom=0 if path.name == 'manifest.json' else None)
            usage = _ledger(root)
            old_size = path.stat().st_size if path.exists() and not path.is_symlink() else 0
            bundle = _bundle_from_path(path)
            bundle_key = str(bundle.relative_to(root)) if bundle is not None else None
            old_bundle = usage["bundles"].get(bundle_key) if bundle_key else 0
            if bundle_key and old_bundle is None:
                old_bundle = _bundle_bytes(bundle)
            new_total = usage["bytes"] + len(payload)
            new_bundle = old_bundle + len(payload)
            reserve = 0 if path.name == "manifest.json" else min(262144, int(_cfg("EXTRACTION_DIAGNOSTICS_MAX_DOCUMENT_BYTES", 1 << 30)) // 4)
            if (new_total + reserve > int(_cfg("EXTRACTION_DIAGNOSTICS_MAX_ROOT_BYTES", 2 << 30))
                    or new_bundle + reserve > int(_cfg("EXTRACTION_DIAGNOSTICS_MAX_DOCUMENT_BYTES", 1 << 30))):
                return False
            # Reserve before writing: a crash can overcount, never undercount.
            usage["bytes"] = new_total
            if bundle_key:
                usage["bundles"][bundle_key] = new_bundle
            _save_ledger(root, usage)
        if not _safe_dir(path.parent) or path.is_symlink():
            return False
        temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            out.write(payload)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(temp, 0o600)
        os.replace(temp, path)
        if root is not None:
            usage["bytes"] = new_total - old_size
            if bundle_key:
                usage["bundles"][bundle_key] = new_bundle - old_size
            _save_ledger(root, usage)
        return True
    except OSError:
        try:
            temp.unlink(missing_ok=True)
        except (OSError, UnboundLocalError):
            pass
        return False
    finally:
        if storage_lock is not None:
            storage_lock.__exit__(None, None, None)
        if lock is not None:
            lock.__exit__(None, None, None)


def _diagnostics_root(path: Path) -> Path | None:
    for parent in (path, *path.parents):
        if parent.name == ".processing-diagnostics":
            return parent
    return None


def _bundle_from_path(path: Path) -> Path | None:
    root = _diagnostics_root(path)
    if root is None:
        return None
    try:
        relative = path.relative_to(root)
        if len(relative.parts) >= 2:
            bundle = root / relative.parts[0] / relative.parts[1]
            return bundle if bundle.is_dir() else None
    except ValueError:
        pass
    return None


def _read_manifest(bundle: Path) -> dict:
    try:
        if not _safe_dir(bundle) or (bundle / "manifest.json").is_symlink():
            return {}
        with (bundle / "manifest.json").open(encoding="utf-8") as source:
            value = json.load(source)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _manifest(bundle: Path, value: dict) -> bool:
    return _write(bundle / "manifest.json", json.dumps(_jsonable(value), ensure_ascii=False, indent=2, sort_keys=True))


def _bundle_bytes(bundle: Path) -> int:
    total = 0
    try:
        for path in bundle.rglob("*"):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                total += path.stat().st_size
            except OSError:
                continue
    except OSError:
        return 10**30
    return total


def _ledger(root: Path) -> dict:
    path = root / ".usage.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8")) if path.is_file() and not path.is_symlink() else None
        if isinstance(value, dict) and type(value.get("bytes")) is int and isinstance(value.get("bundles"), dict):
            return value
    except (OSError, ValueError, TypeError):
        pass
    bundles = {}
    for job in root.iterdir() if root.is_dir() else ():
        if not job.is_dir() or job.is_symlink():
            continue
        for bundle in job.iterdir():
            if bundle.is_dir() and not bundle.is_symlink():
                bundles[str(bundle.relative_to(root))] = _bundle_bytes(bundle)
    root_files = sum(path.stat().st_size for path in root.iterdir()
                     if path.is_file() and not path.is_symlink() and path.name not in {".usage.lock", ".usage.json"}) \
        if root.is_dir() else 0
    return {"bytes": sum(bundles.values()) + root_files, "bundles": bundles}


def _save_ledger(root: Path, value: dict) -> None:
    path = root / ".usage.json"
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as output:
        json.dump(value, output, separators=(",", ":"))
        output.flush()
        os.fsync(output.fileno())
    os.chmod(temp, 0o600)
    os.replace(temp, path)


def _invalidate_ledger(root: Path) -> None:
    try:
        with _root_lock(root):
            (root / ".usage.json").unlink(missing_ok=True)
    except OSError:
        pass


def _quota_ok(bundle: Path) -> bool:
    """Check quotas while holding a cross-process lock.

    ponytail: one root lock keeps quota accounting correct; use per-tenant locks
    only if diagnostics volume becomes a measured throughput bottleneck.
    """
    root = bundle.parents[1]
    if not _mkdir(root):
        return False
    try:
        with _root_lock(root):
            usage = _ledger(root)
            key = str(bundle.relative_to(root))
            bundle_size = usage["bundles"].get(key)
            if bundle_size is None:
                bundle_size = _bundle_bytes(bundle)
            okay = (bundle_size
                    <= int(_cfg("EXTRACTION_DIAGNOSTICS_MAX_DOCUMENT_BYTES", 1 << 30))
                    and usage["bytes"] <= int(_cfg("EXTRACTION_DIAGNOSTICS_MAX_ROOT_BYTES", 2 << 30)))
            return okay
    except (OSError, ValueError):
        return False


def _incomplete(bundle: Path, code: str) -> None:
    try:
        data = _read_manifest(bundle)
        data["incomplete"] = True
        try:
            ensure_capacity(bundle, 0)
        except StorageUnavailable:
            data['incomplete_codes'] = sorted(set(data.get('incomplete_codes', [])) | {'disk_headroom'})
        data["incomplete_codes"] = sorted(set(data.get("incomplete_codes", [])) | {_safe_status(code, "write_failed")})
        _manifest(bundle, data)
    except Exception:
        pass
    logger.warning("extraction_diagnostics_incomplete code=%s", _safe_status(code, "write_failed"))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _source_token(file_path: Path) -> str:
    try:
        digest = sha256()
        with file_path.open('rb') as source:
            for block in iter(lambda: source.read(1 << 20), b''):
                digest.update(block)
        return digest.hexdigest()[:32]
    except OSError:
        digest = sha256(file_path.name.encode()).hexdigest()
    return digest[:32]


def create_bundle(file_path: str | os.PathLike, job_id, company_id, firm_id=None) -> Path | None:
    """Create a private bundle directory, returning ``None`` when disabled/unavailable."""
    if not bool(_cfg("EXTRACTION_DIAGNOSTICS_ENABLED", True)):
        return None
    try:
        source = Path(file_path)
        if source.is_symlink() or not source.is_file():
            return None
        root = _root()
        try:
            job = str(uuid.UUID(str(job_id)))
        except (ValueError, TypeError):
            job = str(uuid.uuid4())
        bundle = root / job / uuid.uuid4().hex
        if not _mkdir(bundle):
            return None
        for directory in (root, root / job, bundle):
            os.chmod(directory, 0o700)
        data = {
            "version": 1,
            "status": "in_progress",
            "created_at": _now(),
            "render_elapsed_seconds": 0.0,
            "job_id": str(job_id),
            "company_id": _jsonable(company_id),
            "firm_id": _jsonable(firm_id),
            "source_basename": source.name[:255],
            "source_token": _source_token(source),
            "attempts": [],
            "pages": [],
        }
        if not _manifest(bundle, data):
            _remove(bundle)
            logger.warning('extraction_diagnostics_incomplete code=create_write_failed')
            return None
        if not _mkdir(bundle / "source"):
            return None
        os.chmod(bundle, 0o700)
        return bundle
    except (OSError, ValueError, TypeError):
        logger.warning("extraction_diagnostics_incomplete code=create_failed")
        return None


def _render_page(page, max_side: int):
    rect = page.rect
    longest = max(float(rect.width), float(rect.height), 1.0)
    scale = min(2.0, max_side / longest)
    return page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB, alpha=False)


def render_remaining(bundle):
    return max(0.0, float(_cfg("EXTRACTION_DIAGNOSTICS_RENDER_BUDGET_SECONDS", 120))
               - float(_read_manifest(bundle).get("render_elapsed_seconds", 0)))


async def run_render(operation, *args):
    """Keep hostile/slow page rendering out of the API process and parser budget."""
    bundle = Path(args[0])
    remaining = render_remaining(bundle)
    if remaining <= 0:
        _incomplete(bundle, 'render_budget')
        if operation == 'finish_attempt':
            _unrendered_attempt(*args)
        return
    environment = {key: os.environ[key] for key in ('PATH', 'LANG', 'LC_ALL') if key in os.environ}
    config = get_settings()
    for name in type(config).model_fields:
        if name == 'DOCS_DIR' or name.startswith('EXTRACTION_DIAGNOSTICS_'):
            environment[name] = str(getattr(config, name))
    environment['PYTHON_DOTENV_DISABLED'] = '1'
    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable, '-m', 'accounting.extraction_diagnostics', operation,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL, env=environment,
            cwd=str(Path(__file__).resolve().parents[1]))
        async with asyncio.timeout(remaining):
            await process.communicate(json.dumps(args, default=str).encode())
        if process.returncode:
            _incomplete(bundle, 'render_worker_failed')
    except TimeoutError:
        data = _read_manifest(bundle)
        data['render_elapsed_seconds'] = float(_cfg('EXTRACTION_DIAGNOSTICS_RENDER_BUDGET_SECONDS', 120))
        _manifest(bundle, data)
        _incomplete(bundle, 'render_budget')
    except OSError:
        _incomplete(bundle, 'render_worker_unavailable')
    except asyncio.CancelledError:
        _incomplete(bundle, 'render_cancelled')
        raise
    finally:
        if process is not None and process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        if process is not None:
            await process.wait()
        if operation == 'finish_attempt' and not any(a.get('name') == args[1] for a in _read_manifest(bundle).get('attempts', [])):
            _unrendered_attempt(*args)


@contextmanager
def _render_clock(bundle):
    started = time.monotonic()
    deadline = started + render_remaining(bundle)
    try:
        yield deadline
    finally:
        data = _read_manifest(bundle)
        data["render_elapsed_seconds"] = float(data.get("render_elapsed_seconds", 0)) + time.monotonic() - started
        data['render_peak_rss_bytes'] = max(data.get('render_peak_rss_bytes', 0), resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == 'darwin' else 1024))
        _manifest(bundle, data)




def capture_source(bundle: Path, file_path: str | os.PathLike) -> None:
    """Render every page sequentially and capture image-region preflight overlays."""
    if not bundle:
        return
    started = time.monotonic()
    try:
        if not bundle.is_dir() or not (bundle / "manifest.json").is_file():
            return
        source = Path(file_path)
        if source.is_symlink() or not source.is_file():
            _incomplete(bundle, "source_unavailable")
            return
        pages_dir, preflight_dir = bundle / "source" / "pages", bundle / "source" / "preflight"
        if not _mkdir(pages_dir) or not _mkdir(preflight_dir):
            _incomplete(bundle, "source_directory_failed")
            return
        max_side = min(2000, max(100, int(_cfg("EXTRACTION_DIAGNOSTICS_MAX_PNG_SIDE", 2000))))
        budget = render_remaining(bundle)
        with fitz.open(source) as document:
            pages = [{"page": number, "state": "skipped", "width": float(page.rect.width),
                      "height": float(page.rect.height), "rotation": int(page.rotation)}
                     for number, page in enumerate(document, 1)]
            data = _read_manifest(bundle)
            data['pages'] = pages
            _manifest(bundle, data)
            for number, page in enumerate(document, 1):
                if time.monotonic() - started >= budget:
                    _incomplete(bundle, "render_budget")
                    break
                try:
                    pix = _render_page(page, max_side)
                    raw = pix.tobytes("png")
                    original = pages_dir / f"page-{number:04d}.png"
                    if not _write(original, raw):
                        _incomplete(bundle, "source_write_failed")
                        continue
                    regions = []
                    for image in page.get_images(full=True):
                        try:
                            for rect in page.get_image_rects(image[0]):
                                try:
                                    rect = rect * page.rotation_matrix
                                except (TypeError, ValueError):
                                    pass
                                x = max(0.0, min(1.0, rect.x0 / page.rect.width))
                                y = max(0.0, min(1.0, rect.y0 / page.rect.height))
                                right = max(x, min(1.0, rect.x1 / page.rect.width))
                                bottom = max(y, min(1.0, rect.y1 / page.rect.height))
                                regions.append({"x": x, "y": y, "w": right - x, "h": bottom - y})
                        except (RuntimeError, ValueError, ZeroDivisionError):
                            continue
                    for region in regions:
                        rect = fitz.Rect(region["x"] * page.rect.width, region["y"] * page.rect.height,
                                         (region["x"] + region["w"]) * page.rect.width,
                                         (region["y"] + region["h"]) * page.rect.height)
                        page.draw_rect(rect * page.derotation_matrix, color=(1, 0, 0), width=2, overlay=True)
                    preflight = _render_page(page, max_side).tobytes('png') if regions else raw
                    if not _write(preflight_dir / f"page-{number:04d}.png", preflight):
                        _incomplete(bundle, "preflight_write_failed")
                    pages[number - 1] = {"page": number, "state": "captured", "width": float(page.rect.width),
                                         "height": float(page.rect.height), "rotation": int(page.rotation),
                                         "image_regions": regions}
                except Exception:
                    _incomplete(bundle, "page_render_failed")
            data = _read_manifest(bundle)
            data["pages"] = pages
            data["source_captured_at"] = _now()
            data["render_elapsed_seconds"] = float(data.get("render_elapsed_seconds", 0)) + time.monotonic() - started
            data['render_peak_rss_bytes'] = max(data.get('render_peak_rss_bytes', 0), resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == 'darwin' else 1024))
            _manifest(bundle, data)
            if not _quota_ok(bundle):
                _incomplete(bundle, "quota")
    except (OSError, RuntimeError, ValueError):
        _incomplete(bundle, "source_capture_failed")


def write_trace(trace_dir: Path, page_number: int, payload: dict) -> None:
    """One worker owns each page trace; replacements are atomic and quota checked."""
    try:
        directory = Path(trace_dir)
        if not 1 <= int(page_number) <= 500 or not _mkdir(directory):
            return
        target = directory / f"page-{page_number:04d}.jsonl"
        if not _write(target, json.dumps(_jsonable(payload), ensure_ascii=False) + "\n"):
            bundle = _bundle_from_path(target)
            if bundle:
                _incomplete(bundle, "trace_write_failed")
    except Exception:
        logger.warning("extraction_diagnostics_incomplete code=trace_write_failed")


def _words_events(candidate, page: int, traces: dict[int, list[dict]]):
    words, events = [], []
    for item in traces.get(page, []):
        words.extend(item.get("words") or [])
        events.extend(item.get("events") or [])
    if isinstance(candidate, dict):
        for report in candidate.get("pages", []):
            if isinstance(report, dict) and report.get("page") == page:
                words.extend(report.get("words") or report.get("actual_words") or [])
                events.extend(report.get("events") or [])
        words.extend(candidate.get("actual_words", {}).get(str(page), []) if isinstance(candidate.get("actual_words"), dict) else [])
    return [w for w in words if isinstance(w, dict)], [e for e in events if isinstance(e, dict)]


def _rect(item: dict, width: int, height: int):
    value = item.get("rect", item)
    if not isinstance(value, dict):
        return None
    try:
        x, y, w, h = (float(value.get(k, 0)) for k in ("x", "y", "w", "h"))
        if max(abs(x), abs(y), abs(w), abs(h)) <= 1.000001:
            x, y, w, h = x * width, y * height, w * width, h * height
        return fitz.Rect(max(0, x), max(0, y), min(width, x + max(0, w)), min(height, y + max(0, h)))
    except (TypeError, ValueError, OverflowError):
        return None


COLORS = {'table': (.95, .5, .08), 'column': (.58, .28, .82),
          'transaction': (.12, .38, .83), 'continuation': (.12, .38, .83),
          'total': (.08, .57, .3), 'balance': (.08, .57, .3),
          'summary': (.08, .57, .3),
          'unresolved': (.9, .12, .15), 'issue': (.9, .12, .15)}
LEGEND = "Orange: table · Purple: columns · Blue: transactions / continuations · Green: totals / balances · Grey: excluded content · Red: unresolved"
STYLE = "body{margin:32px auto;padding:0 24px;max-width:1450px;font:16px/1.55 system-ui;color:#172338;background:#f5f7fb}a{color:#3452b4}header,section{background:white;border:1px solid #dce2ed;border-radius:12px;padding:20px;margin:16px 0}h1{font-size:25px;margin:0 0 12px}h2{font-size:20px}img{max-width:100%;height:auto}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:13px/1.5 monospace}nav{display:flex;gap:16px;flex-wrap:wrap}select{font:inherit;padding:7px}li{margin:7px 0}.muted{color:#56657a}.error{color:#a92028}"


def _html(title, body):
    return '<!doctype html><html lang="en"><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src \'self\' data:; style-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'"><meta name="viewport" content="width=device-width,initial-scale=1"><title>' + html.escape(title) + '</title><style>' + STYLE + '</style><body>' + body + '</body></html>'


def _paint_image(source, events):
    with fitz.open() as document:
        pixmap = fitz.Pixmap(str(source))
        page = document.new_page(width=pixmap.width, height=pixmap.height)
        page.insert_image(page.rect, pixmap=pixmap)
        del pixmap
        shapes = {}
        labels = []

        def border(rect, color, width):
            key = (color, width)
            if key not in shapes:
                shapes[key] = page.new_shape()
            shapes[key].draw_rect(rect)

        for item in events:
            rect = _rect(item, page.rect.width, page.rect.height)
            if not rect or rect.is_empty:
                continue
            kind = str(item.get('kind', 'word'))
            color = COLORS.get(kind, (.45, .49, .55))
            border(rect, color, 1.7)
            for name, column in item.get('columns', {}).items():
                box = _rect(column, page.rect.width, page.rect.height)
                if box and not box.is_empty:
                    border(box, COLORS['column'], .8)
                    labels.append(((box.x0 + 2, max(10, box.y0 - 4)), name, 11, COLORS['column']))
            owner = item.get('owner')
            if owner is not None:
                labels.append(((max(2, rect.x0 - 35), max(11, rect.y0 + 10)), f'T{owner}', 10, color))
        for (color, width), shape in shapes.items():
            shape.finish(color=color, width=width)
            shape.commit()
        for point, label, size, color in labels:
            page.insert_text(point, label, fontsize=size, color=color)
        return page.get_pixmap(colorspace=fitz.csRGB, alpha=False).tobytes('png')


def _word_view(number, words):
    """Browser-drawn boxes reuse the source PNG instead of encoding it twice."""
    boxes = []
    for word in words:
        rect = _rect(word, 1000, 1000)
        if rect and not rect.is_empty:
            boxes.append(f'<rect x="{rect.x0}" y="{rect.y0}" width="{rect.width}" height="{rect.height}"><title>' + html.escape(str(word.get('text', ''))) + '</title></rect>')
    body = f'<header><a href="../page-{number:04d}.html">Parsed structure and text</a><h1>Page {number} · Actual word boxes</h1><p>Each box follows the library’s recorded coordinates. Hover for the extracted word.</p></header>'
    body += f'<div style="position:relative"><img style="display:block;width:100%" src="../../../source/pages/page-{number:04d}.png" alt="Original page"><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 1000" preserveAspectRatio="none" style="position:absolute;inset:0;width:100%;height:100%;fill:transparent;stroke:#1f61d4;stroke-width:.65">' + ''.join(boxes) + '</svg></div>'
    return _html(f'Page {number} word boxes', body)


def _read_page_trace(attempt, bundle, number):
    payloads = []
    for path in (attempt / f'page-{number:04d}.jsonl', bundle / 'traces' / f'page-{number:04d}.jsonl'):
        try:
            if path.is_symlink():
                continue
            payloads.extend(json.loads(line) for line in path.read_text().splitlines() if line.strip())
        except (OSError, ValueError):
            continue
    return payloads


def finish_attempt(bundle: Path, attempt_name, candidate, status, elapsed) -> None:
    if not bundle or not _read_manifest(bundle):
        return
    try:
        attempt = bundle / 'attempts' / _safe_name(attempt_name, 'attempt')
        if not _mkdir(attempt / 'pages') or not _mkdir(attempt / 'wordboxes'):
            _incomplete(bundle, 'attempt_directory_failed')
            return
        if not _write(attempt / 'candidate.json', json.dumps(_jsonable(candidate), ensure_ascii=False, indent=2)):
            _incomplete(bundle, 'candidate_write_failed')
        data = _read_manifest(bundle)
        actual_words, all_events, text_parts, page_states = {}, {}, [], []
        with _render_clock(bundle) as deadline:
            for entry in data.get('pages', []):
                number = entry['page']
                filename = f'page-{number:04d}.png'
                payloads = _read_page_trace(attempt, bundle, number)
                words, events = _words_events(candidate, number, {number: payloads})
                evidence_file = f'page-{number:04d}.json'
                if not _write(attempt / evidence_file, json.dumps(_jsonable({'words': words, 'events': events}), ensure_ascii=False)):
                    _incomplete(bundle, 'trace_page_write_failed')
                actual_words[str(number)] = {'file': evidence_file, 'field': 'words', 'count': len(words)}
                all_events[str(number)] = {'file': evidence_file, 'field': 'events', 'count': len(events)}
                text = ' '.join(str(w.get('text', '')) for w in words)
                text_parts.append(f'Page {number}\n{text}')
                issues = sorted({str(issue) for payload in payloads for issue in payload.get('issues', [])})
                page_status = next((p.get('status', 'read') for p in payloads), 'not_reached')
                source = bundle / 'source' / 'pages' / filename
                captured = False
                if source.is_file() and time.monotonic() < deadline:
                    captured = _write(attempt / 'pages' / filename, _paint_image(source, events))
                if not _write(attempt / 'wordboxes' / f'page-{number:04d}.html', _word_view(number, words)):
                    _incomplete(bundle, 'word_view_write_failed')
                if not captured:
                    _incomplete(bundle, 'render_budget' if time.monotonic() >= deadline else 'attempt_image_unavailable')
                page_states.append({'page': number, 'status': page_status, 'images': 'complete' if captured else 'incomplete', 'issues': issues})
                views = '<nav><a href="../../source/pages/' + filename + f'">Original</a><a href="wordboxes/page-{number:04d}.html">Word boxes</a><a href="pages/' + filename + '">Parsed structure</a></nav>'
                navigation = '<nav><a href="../../index.html">All attempts</a><a href="viewer.html">Page index</a>'
                if number > 1:
                    navigation += f'<a href="page-{number-1:04d}.html">Previous</a>'
                if number < len(data.get('pages', [])):
                    navigation += f'<a href="page-{number+1:04d}.html">Next</a>'
                navigation += '</nav>'
                body = '<header>' + navigation + f'<h1>{html.escape(str(attempt_name))} · Page {number}</h1><p>{html.escape(LEGEND)}</p><p>Status: ' + html.escape(page_status + ('; ' + ', '.join(issues) if issues else '')) + '</p>' + views + '</header>'
                body += ('<section><img src="pages/' + filename + '" alt="Parser boundaries"></section>') if captured else '<section class="error">Image capture incomplete. Original evidence and any available trace remain linked above.</section>'
                continuations = [e for e in events if e.get('kind') == 'continuation' and type(e.get('from_page')) is int]
                if continuations:
                    body += '<section><h2>Continued transactions</h2>' + ''.join(
                        f'<p><a href="page-{e["from_page"]:04d}.html">T{html.escape(str(e.get("owner")))} starts on page {e["from_page"]}</a></p>' for e in continuations) + '</section>'
                body += '<section><h2>Extracted text</h2><pre>' + html.escape(text) + '</pre><details><summary>Actual words, coordinates and parser events</summary><pre>' + html.escape(json.dumps({'words': words, 'events': events}, ensure_ascii=False, indent=2, default=str)) + '</pre></details></section>'
                if not _write(attempt / f'page-{number:04d}.html', _html(f'Page {number}', body)):
                    _incomplete(bundle, 'viewer_write_failed')
        for filename, value in (('actual_words.json', actual_words), ('events.json', all_events)):
            if not _write(attempt / filename, json.dumps(_jsonable(value), ensure_ascii=False)):
                _incomplete(bundle, 'trace_index_write_failed')
        for key in ('readable_text', 'text', 'markdown'):
            if isinstance(candidate.get(key), str):
                text_parts.append(candidate[key])
        _write(attempt / 'readable.txt', '\n\n'.join(text_parts))
        reasons = ', '.join(candidate.get('reasons', [])) or 'All checks passed'
        links = ''.join(f'<li><a href="page-{p["page"]:04d}.html">Page {p["page"]}</a> — {html.escape(p["status"])} / {p["images"]}</li>' for p in page_states)
        body = '<header><a href="../../index.html">All attempts</a><h1>' + html.escape(str(attempt_name)) + '</h1><p>' + html.escape(str(status) + ': ' + reasons) + '</p><p>' + html.escape(LEGEND) + '</p></header><section><ul>' + links + '</ul><a href="../../source/pages/">Original images</a> · <a href="candidate.json">Candidate JSON</a> · <a href="readable.txt">Extracted text</a></section>'
        # Keep supplied readable evidence escaped as well as actual word text.
        body += '<details><summary>Additional text</summary><pre>' + html.escape(candidate.get('readable_text', '')) + '</pre></details>'
        guidance = attempt / 'guidance.json'
        if guidance.is_file():
            body += '<details><summary>Model source evidence and decisions</summary><pre>' + html.escape(guidance.read_text()) + '</pre></details>'
        _write(attempt / 'viewer.html', _html(str(attempt_name), body))
        data = _read_manifest(bundle)
        attempts = [item for item in data.get('attempts', []) if item['name'] != attempt.name]
        attempts.append({'name': attempt.name, 'status': _safe_status(status), 'elapsed_seconds': elapsed,
                         'reasons': candidate.get('reasons', []), 'pages': page_states, 'finished_at': _now()})
        data['attempts'] = attempts
        _manifest(bundle, data)
    except Exception:
        _incomplete(bundle, 'attempt_failed')


def _unrendered_attempt(bundle, attempt_name, candidate, status, elapsed):
    """Retain the candidate and navigable evidence when the image worker cannot run."""
    data = _read_manifest(bundle)
    attempt = bundle / 'attempts' / _safe_name(attempt_name, 'attempt')
    if not data or not _mkdir(attempt):
        return
    _write(attempt / 'candidate.json', json.dumps(_jsonable(candidate), ensure_ascii=False))
    pages = [{'page': p['page'], 'status': 'see_trace', 'images': 'incomplete'} for p in data.get('pages', [])]
    links = ''.join(f'<li>Page {p["page"]}: <a href="../../source/pages/page-{p["page"]:04d}.png">Source</a> · <a href="page-{p["page"]:04d}.jsonl">Available trace</a></li>' for p in pages)
    body = '<header><a href="../../index.html">All attempts</a><h1>' + html.escape(str(attempt_name)) + '</h1><p>Image capture incomplete. Available source images and parser traces are retained.</p></header><section><a href="candidate.json">Candidate and validation reasons</a><ul>' + links + '</ul></section>'
    _write(attempt / 'viewer.html', _html(str(attempt_name), body))
    data['attempts'] = [a for a in data.get('attempts', []) if a.get('name') != attempt.name] + [
        {'name': attempt.name, 'status': _safe_status(status), 'elapsed_seconds': elapsed,
         'reasons': candidate.get('reasons', []), 'pages': pages, 'finished_at': _now()}]
    _manifest(bundle, data)


def capture_ai(bundle: Path, markdowns=None, layout=None, provider='existing_ai_pipeline') -> None:
    try:
        if not bundle:
            return
        directory = bundle / "ai"
        if not _mkdir(directory):
            _incomplete(bundle, 'ai_directory_failed')
            return
        if markdowns is not None:
            if not _mkdir(directory):
                _incomplete(bundle, "ai_directory_failed")
            elif isinstance(markdowns, (list, tuple)):
                for number, markdown in enumerate(markdowns, 1):
                    if isinstance(markdown, str):
                        _write(directory / f"page-{number:04d}.md", markdown)
        if layout is not None:
            _write(directory / "layout.json", json.dumps(_jsonable(layout), ensure_ascii=False, indent=2))
        _write(directory / "evidence.json", json.dumps({"source": provider, "pages": len(markdowns or []), "layout_available": layout is not None}))
        if not _quota_ok(bundle):
            _incomplete(bundle, "quota")
    except Exception:
        _incomplete(bundle, "ai_capture_failed")


def record_recovery(bundle: Path, candidate) -> None:
    """Persist the aggregate recovery result without putting it in the public job."""
    try:
        if not bundle:
            return
        _write(bundle / "recovery.json", json.dumps(_jsonable(candidate), ensure_ascii=False, indent=2, default=str))
        if not _quota_ok(bundle):
            _incomplete(bundle, "quota")
    except Exception:
        _incomplete(bundle, "recovery_write_failed")


def finish_bundle(bundle: Path, route, status="complete", reason=None) -> None:
    if not bundle or not _read_manifest(bundle):
        return
    try:
        data = _read_manifest(bundle)
        data.update({'status': _safe_status(status), 'route': _safe_status(route), 'finished_at': _now()})
        if reason:
            data['reason'] = _safe_status(reason)
        _manifest(bundle, data)
        attempts = ''.join('<li><a href="attempts/' + html.escape(a['name']) + '/viewer.html">' + html.escape(a['name']) + '</a> — ' + html.escape(a['status'] + ': ' + ', '.join(a.get('reasons', []))) + '</li>' for a in data.get('attempts', []))
        pages = ''.join(f'<li>Page {p["page"]}: <a href="source/pages/page-{p["page"]:04d}.png">Original</a> · <a href="source/preflight/page-{p["page"]:04d}.png">Image regions</a> — {html.escape(p.get("state", "unknown"))}</li>' for p in data.get('pages', []))
        body = '<header><h1>Statement extraction evidence</h1><p>' + html.escape(str(data.get('source_basename', 'PDF'))) + '</p><p>Route: <strong>' + html.escape(str(route)) + '</strong> · Status: ' + html.escape(str(status)) + '</p><p>' + html.escape(LEGEND) + '</p></header>'
        if data.get('incomplete'):
            body += '<section class="error">Capture incomplete: ' + html.escape(', '.join(data.get('incomplete_codes', []))) + '</section>'
        body += '<section><h2>Extraction attempts</h2><ul>' + attempts + '</ul><a href="recovery.json">Routing details, including skipped attempts</a> · <a href="manifest.json">Manifest</a></section><section><h2>Source pages</h2><ul>' + pages + '</ul></section>'
        if (bundle / 'ai').is_dir():
            body += '<section><h2>AI preparation evidence</h2><p>Page text and any supplied layout are retained with their provider provenance. No inferred AI row boxes are shown.</p><a href="ai/evidence.json">Evidence index</a></section>'
        _write(bundle / 'index.html', _html('Statement extraction evidence', body))
    except Exception:
        _incomplete(bundle, 'finalize_failed')


def record_job_outcome(job_id, status, reason=None) -> None:
    """Add the durable processing outcome to bundles for one canonical job UUID."""
    try:
        canonical = str(uuid.UUID(str(job_id)))
        root = _root()
        job_dir = root / canonical
        if not job_dir.is_dir() or job_dir.is_symlink() or not _safe_dir(job_dir):
            return
        outcome = _safe_status(status, "unknown")
        error_code = _safe_status(reason, "processing_failed") if reason else None
        for bundle in job_dir.iterdir():
            if (not bundle.is_dir() or bundle.is_symlink() or not _safe_dir(bundle)
                    or not (bundle / "manifest.json").is_file()):
                continue
            data = _read_manifest(bundle)
            if data.get("job_id") not in {canonical, str(job_id)}:
                continue
            data["job_status"] = outcome
            if error_code:
                data["job_error_code"] = error_code
            else:
                data.pop("job_error_code", None)
            if not _manifest(bundle, data):
                logger.warning("extraction_diagnostics_incomplete code=job_outcome_write_failed")
    except Exception:
        # Diagnostic lifecycle metadata must never affect accounting processing.
        logger.warning("extraction_diagnostics_incomplete code=job_outcome_write_failed")
        return


def _iter_bundles(root: Path):
    if not root.is_dir() or not _safe_dir(root):
        return
    try:
        jobs = list(root.iterdir())
    except OSError:
        return
    for job in jobs:
        if not job.is_dir() or job.is_symlink():
            continue
        try:
            bundles = list(job.iterdir())
        except OSError:
            continue
        for bundle in bundles:
            if bundle.is_dir() and not bundle.is_symlink():
                yield bundle


def _remove(bundle: Path) -> bool:
    try:
        if bundle.is_symlink() or not bundle.is_dir() or not _safe_dir(bundle):
            return False
        with _root_lock(bundle.parents[1]):
            shutil.rmtree(bundle)
            (bundle.parents[1] / '.usage.json').unlink(missing_ok=True)
            try:
                bundle.parent.rmdir()
            except OSError:
                pass
        return True
    except OSError:
        return False


def purge_expired(root: str | os.PathLike | None = None) -> int:
    """Delete expired diagnostic bundles; callers invoke this at most hourly."""
    directory = _root(root)
    key = str(directory.resolve())
    with _PURGE_LOCK:
        now = time.monotonic()
        if now - _LAST_PURGE.get(key, float('-inf')) < 3600:
            return 0
        _LAST_PURGE[key] = now
    cutoff = datetime.now(timezone.utc) - timedelta(days=int(_cfg("EXTRACTION_DIAGNOSTICS_RETENTION_DAYS", 7)))
    removed = 0
    for bundle in _iter_bundles(directory) or ():
        manifest = _read_manifest(bundle)
        stamp = manifest.get("finished_at") or manifest.get("created_at")
        try:
            old = datetime.fromisoformat(str(stamp).replace("Z", "+00:00")) < cutoff
        except (TypeError, ValueError):
            try:
                old = datetime.fromtimestamp(bundle.stat().st_mtime, timezone.utc) < cutoff
            except OSError:
                old = False
        if old and _remove(bundle):
            removed += 1
    if removed:
        _invalidate_ledger(directory)
    return removed


def _delete_matching(predicate, root=None) -> int:
    removed = 0
    directory = _root(root)
    for bundle in _iter_bundles(directory) or ():
        manifest = _read_manifest(bundle)
        if predicate(manifest) and _remove(bundle):
            removed += 1
    if removed:
        _invalidate_ledger(directory)
    return removed


def delete_source(file_name, root=None) -> int:
    raw = str(file_name)
    name = Path(raw).name
    if raw != name or name in {"", ".", ".."}:
        return 0
    return _delete_matching(lambda m: m.get("source_basename") == name, root)


def delete_company(company_id, root=None) -> int:
    return _delete_matching(lambda m: str(m.get("company_id")) == str(company_id), root)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('operation', choices=('capture_source', 'finish_attempt'))
    args = parser.parse_args()
    values = json.load(sys.stdin)
    values[0] = Path(values[0])
    globals()[args.operation](*values)


if __name__ == '__main__':
    main()


def delete_job(job_id,root=None):
    return _delete_matching(lambda manifest:str(manifest.get('job_id'))==str(job_id),root)
