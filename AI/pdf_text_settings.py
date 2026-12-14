"""How to obtain per-page markdown before the Gemini extraction stage."""

from __future__ import annotations

from settings import get_settings
from typing import Literal

import fitz

PdfTextExtractionMode = Literal["mistral", "library", "auto"]
EffectiveExtractionMode = Literal["mistral", "library"]

def get_pdf_text_extraction_mode() -> PdfTextExtractionMode:
    return get_settings().PDF_TEXT_EXTRACTION


def infer_extraction_mode_from_pdf(file_path: str) -> EffectiveExtractionMode:
    """
    Sum stripped ``get_text()`` over all pages; divide by page count.
    If average **>** threshold → ``library`` (selectable-text PDF), else ``mistral`` (scan / image PDF).

    Encrypted, corrupt, or unreadable PDFs fall back to ``mistral`` (OCR).
    """
    try:
        doc = fitz.open(file_path)
    except Exception as exc:
        print(f"[PDF] auto: open failed ({exc}) -> mistral")
        return "mistral"

    try:
        if doc.is_encrypted:
            # Empty-password unlock is common for "owner" locks; otherwise OCR.
            try:
                unlocked = bool(doc.authenticate(""))
            except Exception:
                unlocked = False
            if not unlocked:
                print("[PDF] auto: encrypted PDF -> mistral")
                return "mistral"

        n = int(doc.page_count or 0)
        if n <= 0:
            return "mistral"

        # Materialize page text in a plain loop (avoid generator + doc[i] edge cases).
        total = 0
        for page in doc:
            total += len((page.get_text() or "").strip())
    except Exception as exc:
        print(f"[PDF] auto: text probe failed ({exc}) -> mistral")
        return "mistral"
    finally:
        try:
            doc.close()
        except Exception:
            pass

    threshold = get_settings().PDF_AUTO_AVG_CHARS_THRESHOLD
    avg = total / n
    mode: EffectiveExtractionMode = "library" if avg > threshold else "mistral"
    print(
        f"[PDF] auto: {total} chars / {n} page(s), avg {avg:.1f} chars/page "
        f"(library if >{threshold}) -> {mode}"
    )
    return mode


def resolve_extraction_mode_for_pdf(file_path: str) -> EffectiveExtractionMode:
    """Return mistral or library: env ``auto`` is resolved using ``infer_extraction_mode_from_pdf``."""
    mode = get_pdf_text_extraction_mode()
    if mode == "auto":
        return infer_extraction_mode_from_pdf(file_path)
    return mode
