"""Parse JSON objects from Gemini ``response.text`` without regex.

Models sometimes append text after the closing ``}`` (``json.loads`` → "Extra data")
or wrap output in markdown fences. One place handles that for all callers.
"""

from __future__ import annotations

import json
from decimal import Decimal


def _strip_leading_markdown_fence(s: str) -> str:
    s = s.strip()
    if not s.startswith("```"):
        return s
    first_nl = s.find("\n")
    if first_nl != -1:
        s = s[first_nl + 1 :]
    s = s.strip()
    if s.endswith("```"):
        s = s[: s.rfind("```")].rstrip()
    return s.strip()


def parse_first_json_dict(text: str | None) -> dict | None:
    """Return the first top-level JSON object in ``text``, or ``None``.

    Ignores trailing prose after the object. Strips a leading `` ``` `` /
    `` ```json `` fence block when present (no regex).
    """
    s = _strip_leading_markdown_fence((text or "").strip())
    if not s:
        return None
    i = s.find("{")
    if i < 0:
        return None
    try:
        obj, _end = json.JSONDecoder(parse_float=Decimal).raw_decode(s, i)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        return None
