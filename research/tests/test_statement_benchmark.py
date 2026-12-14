"""Offline benchmark provenance, routing and resource-boundary checks."""
import io
import json
import threading
from email.message import Message
from urllib.error import HTTPError

import fitz

from scripts import benchmark_statements as benchmark
from scripts import generate_statement_cases


def test_public_manifest_counts_and_identity_pairs():
    items = benchmark.records()
    assert len(items) == 408
    assert sum(item['source'] == 'agami' for item in items) == 400
    assert sum(item['source'] == 'ayonpal' for item in items) == 3
    assert sum(item['source'] == 'bankstatemently' for item in items) == 5
    assert items[0]['statement_group'] == items[200]['statement_group']
    assert items[100]['statement_group'] == items[300]['statement_group']
    assert items[0]['statement_group'] != items[100]['statement_group']
    assert all(items[index]['split'] == 'dev' for index in (0, 100, 200, 300))
    assert len({item['statement_group'] for item in items}) == 208
    assert all('main/' not in item['url'] for item in items)


def test_inventory_counts_duplicate_documents_without_inventing_layouts(tmp_path):
    first = tmp_path / 'one.pdf'
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((20, 40), 'Synthetic sample')
        doc.save(first)
    second = tmp_path / 'two.pdf'
    second.write_bytes(first.read_bytes())
    items = [{'id': str(index), 'path': str(path), 'source': 'synthetic', 'family': 'one-layout',
              'statement_group': 'same-statement'} for index, path in enumerate((first, second))]
    result = benchmark.inventory(items)
    assert result['summary']['present'] == 2
    assert result['summary']['unique_pdf_sha'] == 1
    assert result['summary']['families'] == result['summary']['statement_groups'] == 1
    assert all(row['page_count'] == 1 and row['classification'] == 'digital' for row in result['records'])


def test_manifest_paths_resolve_for_list_and_object_payloads(tmp_path):
    case = {'id': 'x', 'path': 'x.pdf', 'gold_path': 'x.json'}
    for payload in ([case], {'cases': [case]}):
        manifest = tmp_path / 'manifest.json'
        manifest.write_text(json.dumps(payload))
        item = benchmark._manifest_records([manifest])[0]
        assert item['path'] == str(tmp_path / 'x.pdf')
        assert item['gold_path'] == str(tmp_path / 'x.json')


def test_download_budget_is_checked_before_writing_chunk(tmp_path, monkeypatch):
    response = io.BytesIO(b'12345678')
    response.status = 200
    monkeypatch.setattr(benchmark, 'urlopen', lambda *_args, **_kwargs: response)
    monkeypatch.setattr(benchmark, 'MAX_TOTAL_BYTES', 4)
    destination = tmp_path / 'source.pdf'
    result = benchmark._download({'id': 'test', 'url': 'https://example.test/source.pdf', 'path': str(destination)},
                                 budget={'used': 0, 'lock': threading.Lock()})
    assert result['status'] == 'budget_exceeded'
    assert not destination.exists()
    assert destination.with_suffix('.pdf.part').stat().st_size == 0


def test_download_file_limit_cleans_oversized_partial(tmp_path, monkeypatch):
    response = io.BytesIO(b'12345678')
    response.status = 200
    monkeypatch.setattr(benchmark, 'urlopen', lambda *_args, **_kwargs: response)
    destination = tmp_path / 'source.pdf'
    result = benchmark._download({'id': 'test', 'url': 'https://example.test/source.pdf', 'path': str(destination)}, max_pdf_bytes=4)
    assert result['status'] == 'oversize'
    assert not list(tmp_path.iterdir())


def test_range_416_without_exact_content_range_never_promotes_partial(tmp_path, monkeypatch):
    destination = tmp_path / 'source.pdf'
    partial = destination.with_suffix('.pdf.part')
    partial.write_bytes(b'%PDF-1.4\npartial')
    headers = Message()
    headers['Content-Range'] = 'bytes */99'
    error = HTTPError('https://example.test/source.pdf', 416, 'range', headers, None)
    monkeypatch.setattr(benchmark, 'urlopen', lambda *_args, **_kwargs: (_ for _ in ()).throw(error))
    result = benchmark._download({'id': 'test', 'url': 'https://example.test/source.pdf', 'path': str(destination)})
    assert result['status'] == 'incomplete_range'
    assert not destination.exists() and partial.exists()


def test_exact_416_promotes_only_a_complete_pdf_partial(tmp_path, monkeypatch):
    destination = tmp_path / 'source.pdf'
    partial = destination.with_suffix('.pdf.part')
    payload = b'%PDF-1.4\n%%EOF\n'
    partial.write_bytes(payload)
    headers = Message()
    headers['Content-Range'] = f'bytes */{len(payload)}'
    error = HTTPError('https://example.test/source.pdf', 416, 'range', headers, None)
    monkeypatch.setattr(benchmark, 'urlopen', lambda *_args, **_kwargs: (_ for _ in ()).throw(error))
    result = benchmark._download({'id': 'test', 'url': 'https://example.test/source.pdf', 'path': str(destination)})
    assert result['status'] == 'downloaded' and destination.read_bytes() == payload


def test_short_response_with_content_length_is_kept_for_resume(tmp_path, monkeypatch):
    response = io.BytesIO(b'%PDF-1.4\n')
    response.status = 200
    response.headers = {'Content-Length': '20'}
    monkeypatch.setattr(benchmark, 'urlopen', lambda *_args, **_kwargs: response)
    destination = tmp_path / 'source.pdf'
    result = benchmark._download({'id': 'test', 'url': 'https://example.test/source.pdf', 'path': str(destination)})
    assert result['status'] == 'incomplete_download'
    assert not destination.exists() and destination.with_suffix('.pdf.part').exists()


def test_range_response_must_start_at_partial_length(tmp_path, monkeypatch):
    destination = tmp_path / 'source.pdf'
    partial = destination.with_suffix('.pdf.part')
    partial.write_bytes(b'%PDF-1.4\n')
    response = io.BytesIO(b'%%EOF\n')
    response.status = 206
    response.headers = {'Content-Range': 'bytes 0-5/15', 'Content-Length': '6'}
    monkeypatch.setattr(benchmark, 'urlopen', lambda *_args, **_kwargs: response)
    result = benchmark._download({'id': 'test', 'url': 'https://example.test/source.pdf', 'path': str(destination)})
    assert result['status'] == 'range_mismatch'
    assert not destination.exists() and partial.read_bytes() == b'%PDF-1.4\n'


def test_range_response_uses_content_range_total_to_reject_short_body(tmp_path, monkeypatch):
    destination = tmp_path / 'source.pdf'
    partial = destination.with_suffix('.pdf.part')
    partial.write_bytes(b'%PDF-1.4\n')
    response = io.BytesIO(b'%%EO')
    response.status = 206
    response.headers = {'Content-Range': 'bytes 9-14/15', 'Content-Length': '6'}
    monkeypatch.setattr(benchmark, 'urlopen', lambda *_args, **_kwargs: response)
    result = benchmark._download({'id': 'test', 'url': 'https://example.test/source.pdf', 'path': str(destination)})
    assert result['status'] == 'incomplete_download'
    assert not destination.exists() and partial.exists()


def test_unavailable_sources_are_reported(tmp_path):
    item = {'id': 'missing', 'path': str(tmp_path / 'missing.pdf'), 'source': 'synthetic', 'family': 'f', 'statement_group': 'g'}
    result = benchmark.inventory([item])
    assert result['summary']['unavailable'] == ['missing']
    assert result['summary']['present'] == 0


def test_worker_defaults_to_layered_recovery_and_keeps_attempt_metadata(monkeypatch, tmp_path):
    calls = {}

    class FakeProcess:
        pid = 42
        returncode = 0

        def communicate(self, timeout):
            calls['timeout'] = timeout
            return json.dumps({'accepted': False, 'reasons': ['needs_ocr'], 'attempts': [
                {'strategy': 'existing', 'status': 'rejected'}]}), '__BENCH_RSS_KB=1234'

    def fake_popen(command, **kwargs):
        calls['command'] = command
        calls['kwargs'] = kwargs
        return FakeProcess()

    monkeypatch.setattr(benchmark.subprocess, 'Popen', fake_popen)
    result = benchmark._worker({'path': str(tmp_path / 'statement.pdf')}, 17,
                               attempt_timeout=4, trace_root=tmp_path / 'traces')
    assert calls['command'][4:8] == ['-m', 'accounting.local_recovery', str(tmp_path / 'statement.pdf'), '--timeout']
    assert '--attempt-timeout' in calls['command']
    assert calls['kwargs']['env']['PYTHON_DOTENV_DISABLED'] == '1'
    assert result['worker_rss_kb'] == 1234


def test_worker_single_strategy_uses_frozen_parser_root(monkeypatch, tmp_path):
    calls = {}

    class FakeProcess:
        pid = 43
        returncode = 0

        def communicate(self, timeout):
            return json.dumps({'accepted': True, 'transactions': []}), '__BENCH_RSS_KB=99'

    def fake_popen(command, **kwargs):
        calls['command'] = command
        calls['kwargs'] = kwargs
        return FakeProcess()

    monkeypatch.setattr(benchmark.subprocess, 'Popen', fake_popen)
    baseline = tmp_path / 'baseline'
    benchmark._worker({'path': 'statement.pdf'}, 9, single_strategy='existing', parser_root=baseline)
    assert 'accounting.local_statement' in calls['command']
    assert '--strategy' not in calls['command']
    assert '--no-ocr' in calls['command']
    assert calls['kwargs']['cwd'] == baseline


def test_debug_bundle_exposes_actual_words_and_events(tmp_path):
    case = generate_statement_cases._case_labels(20260401, tmp_path, count=1)[0]
    generate_statement_cases._precompute_source_points(case)
    generate_statement_cases.render_case(case)
    output = tmp_path / 'debug'

    benchmark.debug_document(case.pdf_path, output, [1], timeout=20, attempt_timeout=5)

    bundles = list((output / '.processing-diagnostics').glob('*/*'))
    assert len(bundles) == 1
    bundle = bundles[0]
    attempt = bundle / 'attempts' / '01-existing'
    evidence = json.loads((attempt / 'page-0001.json').read_text())
    assert evidence['words']
    assert evidence['events']
    assert any(word['text'] == 'Synthetic' for word in evidence['words'])
    assert (attempt / 'page-0001.jsonl').is_file()
    assert not (bundle / 'traces').exists()
