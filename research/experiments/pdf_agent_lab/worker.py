"""Container entry point. This image never contains credentials or gold labels."""
from contextlib import redirect_stdout, redirect_stderr
import io
import json
import resource
import sys
import time

from .common import dumps
from .pdf_tools import PDFTools


def execute(request):
    started = time.monotonic()
    resource.setrlimit(resource.RLIMIT_NOFILE, (128, 128))
    resource.setrlimit(resource.RLIMIT_FSIZE, (8 * 1024 * 1024, 8 * 1024 * 1024))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    pdf = PDFTools('/input.pdf')
    try:
        if request['operation'] == 'python':
            code = request['code']
            if not isinstance(code, str) or len(code.encode()) > 100000:
                raise ValueError('parser_code_too_large')
            namespace = {'__name__': 'lab_candidate'}
            # OS isolation is the boundary; exec restrictions would not sandbox Python.
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                exec(compile(code, '<lab-candidate>', 'exec'), namespace)
                result = namespace['extract'](pdf)
        elif request['operation'] == 'reader':
            with redirect_stdout(io.StringIO()):
                if request['strategy'] == 'evidence':
                    from accounting.statement_hints import read_evidence
                    result = read_evidence('/input.pdf')
                else:
                    from accounting.local_statement import extract_local_statement
                    result = extract_local_statement('/input.pdf', strategy=request['strategy'], hints=request.get('hints'))
        elif request['operation'] == 'baseline':
            from accounting.local_contract import _valid_local_candidate
            from accounting.local_recovery import decode_candidate
            from accounting.local_statement import extract_local_statement
            for strategy in ('existing', 'pymupdf'):
                with redirect_stdout(io.StringIO()):
                    raw = extract_local_statement('/input.pdf', strategy=strategy)
                result = decode_candidate(dumps(raw))
                if _valid_local_candidate(result) or _valid_local_candidate(result, for_review=True):
                    result['review_required'] = _valid_local_candidate(result, for_review=True)
                    break
        else:
            raise ValueError('invalid_worker_operation')
        return {'result': result, 'elapsed_seconds': time.monotonic() - started,
                'peak_rss_kib': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}
    finally:
        pdf.close()


def main():
    import fitz
    fitz.TOOLS.mupdf_display_errors(False)
    fitz.TOOLS.mupdf_display_warnings(False)
    try:
        request = json.loads(sys.stdin.buffer.read(200001))
        result = execute(request)
        result['pdf_library_warnings'] = fitz.TOOLS.mupdf_warnings()
        raw = dumps(result)
        if len(raw.encode()) > 8 * 1024 * 1024:
            raise ValueError('worker_output_too_large')
        print(raw)
    except Exception as exc:
        print(dumps({'error': type(exc).__name__, 'reason': str(exc)[:300]}))
        raise SystemExit(1) from None


if __name__ == '__main__':
    main()
