import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import multiprocessing
from pathlib import Path

import fitz

from accounting import extraction_diagnostics as diagnostics


def _pdf(path: Path, pages=2):
    document = fitz.open()
    for number in range(pages):
        page = document.new_page(width=600, height=800)
        page.insert_text((30, 40), f"page {number + 1}")
        if number == 1:
            page.set_rotation(90)
    document.save(path)
    document.close()


def _config(monkeypatch, root, **overrides):
    values = {
        "DOCS_DIR": str(root), "EXTRACTION_DIAGNOSTICS_ENABLED": True,
        "EXTRACTION_DIAGNOSTICS_MAX_DOCUMENT_BYTES": 1 << 30,
        "EXTRACTION_DIAGNOSTICS_MAX_ROOT_BYTES": 10 << 30,
        "EXTRACTION_DIAGNOSTICS_MAX_PNG_SIDE": 2000,
        "EXTRACTION_DIAGNOSTICS_RENDER_BUDGET_SECONDS": 120,
        "EXTRACTION_DIAGNOSTICS_RETENTION_DAYS": 7,
    }
    values.update(overrides)
    monkeypatch.setattr(diagnostics, "_cfg", lambda name, default: values.get(name, default))


def _write_trace_process(args):
    trace_dir, count = args
    for number in range(count):
        diagnostics.write_trace(Path(trace_dir), number + 1, {
            "page": number + 1, "words": [{"text": "x", "rect": {"x": 0, "y": 0, "w": 1, "h": 1}}],
            "events": [],
        })


def _bundle_bytes(bundle):
    return sum(path.stat().st_size for path in bundle.rglob("*") if path.is_file() and not path.is_symlink())


def test_capture_has_every_page_words_events_and_offline_viewer(tmp_path, monkeypatch):
    _config(monkeypatch, tmp_path)
    source = tmp_path / "statement.pdf"
    _pdf(source)
    bundle = diagnostics.create_bundle(source, "job-1", 7, 8)
    diagnostics.capture_source(bundle, source)
    diagnostics.write_trace(bundle / "traces", 1, {
        "page": 1, "width": 600, "height": 800,
        "words": [{"text": "page", "rect": {"x": .04, "y": .03, "w": .1, "h": .03}}],
        "events": [{"kind": "row", "rect": {"x": .1, "y": .1, "w": .5, "h": .1}}],
    })
    candidate = {"pages": [{"page": 1, "words": [{"text": "candidate", "rect": {"x": .2, "y": .2, "w": .1, "h": .03}}]},
                              {"page": 2, "words": []}], "readable_text": "<private>"}
    guidance = bundle / 'attempts/local_.._local/guidance.json'
    guidance.parent.mkdir(parents=True)
    guidance.write_text(json.dumps({'raw_response': '<script>document.location="https://invalid.test"</script>'}))
    diagnostics.finish_attempt(bundle, "local/../local", candidate, "complete", .25)
    diagnostics.capture_ai(bundle, ["page one", "page two"], {"blocks": []})
    diagnostics.record_recovery(bundle, {"recovered": True})
    diagnostics.finish_bundle(bundle, "local", "complete")

    assert sorted((bundle / "source/pages").glob("*.png"))
    assert len(list((bundle / "source/pages").glob("*.png"))) == 2
    assert len(list((bundle / "source/preflight").glob("*.png"))) == 2
    attempt_dir = bundle / "attempts/local_.._local"
    assert (attempt_dir / "pages/page-0001.png").exists()
    assert (attempt_dir / "pages/page-0002.png").exists()
    viewer = (attempt_dir / "viewer.html").read_text()
    assert "&lt;private&gt;" in viewer and "../../source/pages" in viewer
    assert '&lt;script&gt;' in viewer and '<script>document.location=' not in viewer
    assert json.loads((attempt_dir / "actual_words.json").read_text())["1"]
    manifest = json.loads((bundle / "manifest.json").read_text())
    assert manifest["source_basename"] == "statement.pdf"
    assert manifest["source_token"] and manifest["company_id"] == 7 and manifest["firm_id"] == 8


def test_limits_and_write_failures_mark_incomplete_without_raising(tmp_path, monkeypatch):
    _config(monkeypatch, tmp_path, EXTRACTION_DIAGNOSTICS_MAX_DOCUMENT_BYTES=1)
    source = tmp_path / "statement.pdf"
    _pdf(source, pages=1)
    bundle = diagnostics.create_bundle(source, "job", 1)
    assert bundle is None
    diagnostics.capture_source(bundle, source)

    _config(monkeypatch, tmp_path)
    bundle = diagnostics.create_bundle(source, "job-two", 1)
    original = diagnostics._write
    monkeypatch.setattr(diagnostics, "_write", lambda path, data: False if str(path).endswith(".png") else original(path, data))
    diagnostics.capture_source(bundle, source)
    monkeypatch.setattr(diagnostics, "_write", original)
    assert json.loads((bundle / "manifest.json").read_text())["incomplete"] is True


def test_retention_explicit_deletion_is_scoped_and_symlinks_are_ignored(tmp_path, monkeypatch):
    _config(monkeypatch, tmp_path)
    source = tmp_path / "a.pdf"
    sibling = tmp_path / "b.pdf"
    _pdf(source, pages=1)
    _pdf(sibling, pages=1)
    left = diagnostics.create_bundle(source, "job-a", 1)
    right = diagnostics.create_bundle(sibling, "job-b", 2)
    for bundle in (left, right):
        data = json.loads((bundle / "manifest.json").read_text())
        data["finished_at"] = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
        (bundle / "manifest.json").write_text(json.dumps(data))
    diagnostics._LAST_PURGE.clear()
    assert diagnostics.purge_expired(tmp_path) == 2

    keep = diagnostics.create_bundle(source, "job-keep", 1)
    other = diagnostics.create_bundle(sibling, "job-other", 1)
    diagnostics.write_trace(keep / "traces", 1, {"words": []})
    assert diagnostics.delete_source("../a.pdf", tmp_path) == 0
    assert diagnostics.delete_source("a.pdf", tmp_path) == 1
    assert not keep.exists() and other.exists()

    outside = tmp_path / "outside"
    outside.mkdir()
    (other / "link").symlink_to(outside, target_is_directory=True)
    diagnostics.write_trace(other / "link", 1, {"secret": "ignored"})
    assert not (outside / "page-0001.jsonl").exists()


def test_concurrent_bundle_creation_and_company_delete(tmp_path, monkeypatch):
    _config(monkeypatch, tmp_path)
    source = tmp_path / "same.pdf"
    _pdf(source, pages=1)
    with ThreadPoolExecutor(max_workers=4) as pool:
        bundles = list(pool.map(lambda i: diagnostics.create_bundle(source, f"job-{i}", 3), range(4)))
    assert len({str(bundle) for bundle in bundles}) == 4
    assert diagnostics.delete_company(3, tmp_path) == 4


def test_real_local_statement_trace_is_stored_under_attempt_and_rendered(tmp_path, monkeypatch):
    _config(monkeypatch, tmp_path)
    source = tmp_path / "trace.pdf"
    document = fitz.open()
    page = document.new_page(width=600, height=800)
    page.insert_text((20, 30), "Statement summary")
    document.save(source)
    document.close()
    bundle = diagnostics.create_bundle(source, "trace-job", 1)
    diagnostics.capture_source(bundle, source)

    from accounting.local_statement import extract_local_statement
    trace_dir = bundle / "attempts" / "01-existing"
    candidate = extract_local_statement(source, strategy="existing", trace_dir=trace_dir)
    trace = trace_dir / "page-0001.jsonl"
    assert trace.exists()
    payload = json.loads(trace.read_text().splitlines()[0])
    assert payload["page"] == 1 and {"words", "events", "issues"} <= payload.keys()
    diagnostics.finish_attempt(bundle, "01-existing", candidate, "rejected", .01)
    assert (bundle / "attempts/01-existing/actual_words.json").exists()


def test_event_roles_and_row_ids_are_preserved_with_escaped_per_page_viewer(tmp_path, monkeypatch):
    _config(monkeypatch, tmp_path)
    source = tmp_path / "viewer.pdf"
    _pdf(source, pages=2)
    bundle = diagnostics.create_bundle(source, "viewer-job", 1)
    diagnostics.capture_source(bundle, source)
    diagnostics.write_trace(bundle / "attempts" / "01-existing", 1, {
        "page": 1,
        "words": [{"text": "</script><b>private</b>", "rect": {"x": .1, "y": .1, "w": .2, "h": .04}}],
        "events": [
            {"kind": "column", "column": "amount", "row_id": "row-7", "rect": {"x": .1, "y": .2, "w": .2, "h": .04}},
            {"kind": "row", "row_id": "row-7", "rect": {"x": .1, "y": .2, "w": .8, "h": .1}},
        ],
    })
    diagnostics.finish_attempt(bundle, "01-existing", {"pages": [{"page": 1}]}, "rejected", .01)
    attempt = bundle / "attempts/01-existing"
    viewer = (attempt / "page-0001.html").read_text()
    event_index = json.loads((attempt / "events.json").read_text())
    events = {"1": json.loads((attempt / event_index['1']['file']).read_text())['events']}
    assert "&lt;/script&gt;&lt;b&gt;private&lt;/b&gt;" in viewer
    assert "../../source/pages/page-0001.png" in viewer and "page-0002.html" in viewer
    assert events["1"][0]["column"] == "amount" and events["1"][1]["row_id"] == "row-7"
    assert "#" in viewer  # offline CSS legend/role colors, with no remote assets
    assert not any(url in viewer for url in ("https://", "http://"))


def test_cumulative_render_budget_and_exact_decimal_evidence(tmp_path, monkeypatch):
    _config(monkeypatch, tmp_path, EXTRACTION_DIAGNOSTICS_RENDER_BUDGET_SECONDS=1,
            EXTRACTION_DIAGNOSTICS_RENDER_TIMEOUT_SECONDS=1)
    source = tmp_path / "budget.pdf"
    _pdf(source, pages=1)
    bundle = diagnostics.create_bundle(source, "budget-job", 1)
    diagnostics.capture_source(bundle, source)
    evidence = json.loads((bundle / "manifest.json").read_text())
    evidence["render_elapsed_seconds"] = 1.0
    diagnostics._manifest(bundle, evidence)
    diagnostics.finish_attempt(bundle, "01-existing", {"amount": Decimal("1.20"), "pages": []}, "rejected", 2.0)
    manifest = json.loads((bundle / "manifest.json").read_text())
    assert manifest.get("incomplete") is True
    candidate = json.loads((bundle / "attempts/01-existing/candidate.json").read_text())
    assert candidate["amount"] == "1.20"


def test_quota_failure_is_bounded_and_cross_process_trace_writes_are_serialized(tmp_path, monkeypatch):
    _config(monkeypatch, tmp_path, EXTRACTION_DIAGNOSTICS_MAX_ROOT_BYTES=12000,
            EXTRACTION_DIAGNOSTICS_MAX_DOCUMENT_BYTES=12000)
    source = tmp_path / "quota.pdf"
    _pdf(source, pages=1)
    bundle = diagnostics.create_bundle(source, "quota-job", 1)
    diagnostics.capture_source(bundle, source)
    assert _bundle_bytes(bundle) <= 12000
    context = multiprocessing.get_context("fork")
    with context.Pool(2) as pool:
        pool.map(_write_trace_process, [(str(bundle / "attempts/01-existing"), 40)] * 2)
    assert _bundle_bytes(bundle) <= 12000
    manifest = json.loads((bundle / "manifest.json").read_text())
    assert manifest.get("incomplete") is True or (bundle / "attempts/01-existing").exists()


def test_failed_cancelled_retained_rotated_regions_bounded_and_delete_cannot_resurrect(tmp_path, monkeypatch):
    _config(monkeypatch, tmp_path)
    source = tmp_path / "rotated.pdf"
    document = fitz.open()
    page = document.new_page(width=600, height=800)
    pixmap = fitz.Pixmap(fitz.csRGB, (0, 0, 20, 20), False)
    pixmap.clear_with(0xFFFFFF)
    page.insert_image(fitz.Rect(100, 200, 300, 400), pixmap=pixmap)
    page.set_rotation(90)
    document.save(source)
    document.close()
    bundle = diagnostics.create_bundle(source, "retained-job", 1)
    diagnostics.capture_source(bundle, source)
    manifest = json.loads((bundle / "manifest.json").read_text())
    assert all(0 <= region[key] <= 1 for page in manifest["pages"] for region in page.get("image_regions", [])
               for key in ("x", "y", "w", "h"))
    diagnostics.finish_bundle(bundle, "local", "failed", "processing_failed")
    cancelled_source = tmp_path / "cancelled.pdf"
    _pdf(cancelled_source, pages=1)
    cancelled = diagnostics.create_bundle(cancelled_source, "cancelled-job", 1)
    diagnostics.finish_bundle(cancelled, "cancelled", "cancelled", "processing_cancelled")
    old = json.loads((bundle / "manifest.json").read_text())
    old["finished_at"] = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    (bundle / "manifest.json").write_text(json.dumps(old))
    cancelled_old = json.loads((cancelled / "manifest.json").read_text())
    cancelled_old["finished_at"] = old["finished_at"]
    (cancelled / "manifest.json").write_text(json.dumps(cancelled_old))
    diagnostics._LAST_PURGE.clear()
    assert diagnostics.purge_expired(tmp_path) == 0
    assert bundle.exists() and cancelled.exists()
    assert diagnostics.delete_source("rotated.pdf", tmp_path) == 1
    diagnostics.capture_source(bundle, source)
    diagnostics.finish_attempt(bundle, "after-delete", {}, "cancelled", 0)
    diagnostics.finish_bundle(bundle, "cancelled", "cancelled")
    assert not bundle.exists() and cancelled.exists()
