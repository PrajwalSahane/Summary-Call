import asyncio
from google.genai import types
from structured_outputs.structured_output import BankStatement
from AI.gemini_json_response import parse_first_json_dict
from AI.prompts import _SYSTEM_PROMPT, _USER_PROMPT, bank_context
from settings import get_settings
from AI.gemini_client import get_client, retry_rejection, usage_from_response


async def generate_response(
    pages_bytes: list[bytes],
    markdowns: list[str],
    page_numbers: list[int],
    prev_tail_transaction: dict | None = None,
    account_holder_hint: str | None = None,
) -> tuple[dict, dict[str, int]]:
    """
    Send a batch of PDF pages + their per-page extracted markdown to Gemini in one call.

    Parameters
    ----------
    pages_bytes           : list of raw single-page PDF bytes (up to 10)
    markdowns             : list of markdown strings (Mistral OCR or library), one per page
    page_numbers          : list of 1-indexed PDF page numbers matching each entry
    prev_tail_transaction : last transaction dict from the previous batch; used
                            to absorb cross-batch page-bleeding continuations
    account_holder_hint   : company / account-holder name for Contra classification

    Returns
    -------
    (parsed_json, usage) where usage is ``prompt`` / ``output`` / ``thinking`` token counts.
    """
    contents = bank_context(page_numbers, prev_tail_transaction, account_holder_hint)

    for page_bytes, markdown, page_num in zip(pages_bytes, markdowns, page_numbers):
        contents.append(f"--- PDF Page {page_num} ---")
        contents.append(types.Part.from_bytes(data=page_bytes, mime_type="application/pdf"))
        contents.append(f"[Page {page_num} extracted markdown]\n{markdown}")

    contents.append(_USER_PROMPT)

    for attempt in range(3):
        try:
            print(f"  [Gemini] Attempt {attempt + 1} "
                  f"(pages {page_numbers[0]}–{page_numbers[-1]}) …")
            response = await asyncio.to_thread(
                get_client().models.generate_content,
                model=get_settings().GEMINI_MODEL,
                contents=contents,
                config=types.GenerateContentConfig(
                    system_instruction=_SYSTEM_PROMPT,
                    response_mime_type="application/json",
                    response_schema=BankStatement,
                    temperature=0.0,
                    thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.MINIMAL)
                ),
            )
            um = getattr(response, "usage_metadata", None)
            if um is not None:
                print(
                    f"  [Gemini] tokens — "
                    f"pages {page_numbers[0]} - {page_numbers[-1]} "
                    f"in:{getattr(um, 'prompt_token_count', 0)}  "
                    f"out:{getattr(um, 'candidates_token_count', 0)} "
                    f"thinking: {getattr(um, 'thoughts_token_count', 0)}"
                )
            text = getattr(response, "text", "") or ""
            raw = parse_first_json_dict(text) if text else None
            if raw is None:
                raw = {}
            validated = BankStatement.model_validate(raw)
            return validated.model_dump(), usage_from_response(response)

        except Exception as exc:
            await retry_rejection(exc, attempt, 'transactions')

    return {}, {'prompt': 0, 'output': 0, 'thinking': 0}
