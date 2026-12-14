import asyncio
from google.genai import types
from structured_outputs.structured_output import BalanceSummary
from AI.gemini_json_response import parse_first_json_dict
from AI.prompts import _SUMMARY_SYSTEM_PROMPT, _SUMMARY_USER_PROMPT
from settings import get_settings
from AI.gemini_client import get_client, retry_rejection, usage_from_response


async def generate_summary(
    pages_bytes: list[bytes],
    markdowns: list[str],
    page_numbers: list[int],
) -> tuple[dict, dict[str, int]]:
    """Extract statement-level totals from selected pages."""
    if not pages_bytes:
        return {}, {'prompt': 0, 'output': 0, 'thinking': 0}

    contents = []
    for page_bytes, markdown, page_num in zip(pages_bytes, markdowns, page_numbers):
        contents.append(f"--- PDF Page {page_num} ---")
        contents.append(types.Part.from_bytes(data=page_bytes, mime_type="application/pdf"))
        contents.append(f"[Page {page_num} extracted markdown]\n{markdown}")

    contents.append(_SUMMARY_USER_PROMPT)

    for attempt in range(3):
        try:
            print(
                f"  [Gemini-Summary] Attempt {attempt + 1} "
                f"(pages {page_numbers[0]}–{page_numbers[-1]}) …"
            )
            response = await asyncio.to_thread(
                get_client().models.generate_content,
                model=get_settings().GEMINI_MODEL,
                contents=contents,
                config=types.GenerateContentConfig(
                    system_instruction=_SUMMARY_SYSTEM_PROMPT,
                    response_mime_type="application/json",
                    response_schema=BalanceSummary,
                    temperature=0.0,
                    thinking_config=types.ThinkingConfig(
                        thinking_level=types.ThinkingLevel.MINIMAL
                    ),
                ),
            )

            usage = usage_from_response(response)
            # SDK-parsed numbers may already be floats; raw JSON retains paise.
            text = getattr(response, "text", "") or ""
            if text:
                raw = parse_first_json_dict(text)
                if raw:
                    return BalanceSummary.model_validate(raw).model_dump(), usage
            return {}, usage
        except Exception as exc:
            await retry_rejection(exc, attempt, 'summary')

    return {}, {'prompt': 0, 'output': 0, 'thinking': 0}
