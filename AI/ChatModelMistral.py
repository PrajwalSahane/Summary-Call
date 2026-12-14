"""
ChatModelMistral.py — Mistral OCR utility
──────────────────────────────────────────
Splits a PDF page by page and sends each single-page PDF to
mistral-ocr-latest. Up to 3 pages are queued concurrently, with
at most 2 active Mistral upload/OCR calls; results are page-ordered.
"""

import threading
import time
from collections.abc import Callable

import fitz
import httpx
from concurrent.futures import ThreadPoolExecutor, as_completed
from mistralai import Mistral
from mistralai.models.sdkerror import SDKError as MistralSDKError
from structured_outputs.structured_output import BankStatement
from settings import get_settings


_thread_local = threading.local()


def _client() -> Mistral:
    """One Mistral client per worker thread (SDK/HTTP is not safe to share across threads)."""
    c = getattr(_thread_local, "mistral", None)
    if c is None:
        c = Mistral(api_key=get_settings().MISTRAL_API_KEY, retry_config=None)
        _thread_local.mistral = c
    return c
_OCR_MODEL = "mistral-ocr-latest"
_WORKERS   = 3
_MAX_RETRIES = 3
# Per-request OCR timeout (ms); slow pages / network need headroom
_OCR_TIMEOUT_MS = 300_000
# Cap concurrent Mistral upload/OCR calls (parallel bursts often return 400/404)
_mistral_slot = threading.Semaphore(2)


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, (httpx.ReadTimeout, httpx.WriteTimeout, httpx.RemoteProtocolError)):
        return False
    if isinstance(
        exc,
        (
            httpx.ReadTimeout,
            httpx.ConnectTimeout,
            httpx.WriteTimeout,
            httpx.PoolTimeout,
            httpx.TimeoutException,
            httpx.RemoteProtocolError,
            httpx.ConnectError,
        ),
    ):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        return code in (429, 503)
    # Mistral SDK wraps HTTP errors (not httpx.HTTPStatusError)
    if isinstance(exc, MistralSDKError):
        try:
            code = exc.raw_response.status_code
            # 404 after upload can be propagation lag; retry only explicit overload/not-found responses.
            return code in (429, 503, 404)
        except Exception:
            pass
        msg = str(exc).lower()
        if "file not found" in msg or "not found" in msg:
            return True
        return False
    # Some SDK paths surface only a message
    return False


def _normalize_page_pdf(page_bytes: bytes, page_num: int) -> bytes:
    """Ensure single-page bytes are a valid PDF before upload."""
    if not page_bytes or len(page_bytes) < 32:
        raise ValueError(f"[OCR] Page {page_num}: empty or too small to upload")
    doc = fitz.open(stream=page_bytes, filetype="pdf")
    try:
        if doc.page_count < 1:
            raise ValueError(f"[OCR] Page {page_num}: PDF has no pages")
        return doc.tobytes()
    finally:
        doc.close()


def _ocr_single_page(page_bytes: bytes, page_num: int, stop=None) -> str:
    """Upload a single-page PDF to Mistral OCR and return its markdown."""
    client = _client()
    page_bytes = _normalize_page_pdf(page_bytes, page_num)
    for attempt in range(_MAX_RETRIES):
        if stop is not None and stop.is_set():
            raise TimeoutError("Processing job stopped")
        uploaded_id = None
        try:
            with _mistral_slot:
                if stop is not None and stop.is_set():
                    raise TimeoutError("Processing job stopped")
                uploaded = client.files.upload(
                    file={"file_name": f"page_{page_num}.pdf", "content": page_bytes},
                    purpose="ocr",
                )
                uploaded_id = uploaded.id
                # file_id avoids signed-URL propagation races under parallel OCR
                ocr_resp = client.ocr.process(
                    model=_OCR_MODEL,
                    document={"type": "file", "file_id": uploaded_id},
                    include_image_base64=False,
                    timeout_ms=_OCR_TIMEOUT_MS,
                    document_annotation_format={
                        "type": "json_schema",
                        "json_schema": {
                            "name": "statement_extraction",
                            "strict": True,
                            "schema": BankStatement.model_json_schema(),
                        },
                    },
                )

                markdown = ocr_resp.pages[0].markdown if ocr_resp.pages else ""

                try:
                    client.files.delete(file_id=uploaded_id)
                except Exception:
                    pass

            return markdown

        except Exception as exc:
            if uploaded_id:
                try:
                    client.files.delete(file_id=uploaded_id)
                except Exception:
                    pass

            if not _is_retryable(exc) or attempt == _MAX_RETRIES - 1:
                raise

            delay = min(2**attempt, 60)
            print(
                f"[OCR] Page {page_num} attempt {attempt + 1}/{_MAX_RETRIES} "
                f"failed ({type(exc).__name__}) — retry in {delay}s …"
            )
            time.sleep(delay)


def generate_response(
    file_path: str,
    *,
    on_page_done: Callable[[int, int], None] | None = None,
) -> list[str]:
    """
    Split PDF into individual pages and OCR with limited parallel Mistral calls.
    Returns a list of markdown strings in page order.

    If ``on_page_done`` is set, it is called as ``(pages_completed, total_pages)``
    after each page finishes (from a worker thread).
    """
    doc = fitz.open(file_path)
    total = len(doc)
    print(f"[OCR] {total} page(s) found — processing {_WORKERS} at a time …")

    # Extract all page bytes up front (fast, in-memory)
    pages: list[tuple[int, bytes]] = []
    for i in range(total):
        single = fitz.open()
        single.insert_pdf(doc, from_page=i, to_page=i)
        pages.append((i, single.tobytes()))
        single.close()
    doc.close()

    results: dict[int, str] = {}

    from accounting.processing import cancellation
    stop = cancellation.get()
    with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
        futures = {
            pool.submit(_ocr_single_page, page_bytes, i + 1, stop): i
            for i, page_bytes in pages
        }
        for future in as_completed(futures):
            i = futures[future]
            markdown = future.result()
            results[i] = markdown
            print(f"[OCR] Page {i + 1}/{total} ✓ ({len(markdown)} chars)")
            if on_page_done is not None and total > 0:
                on_page_done(len(results), total)

    print(f"[OCR] Done — {total} page(s) extracted.")
    return [results[i] for i in range(total)]
