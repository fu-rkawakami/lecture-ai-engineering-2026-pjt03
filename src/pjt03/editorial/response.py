"""Accept a single JSON object or a single JSON code block. No text extraction."""

import json
import re

from pjt03.editorial.selection import Hold


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _invalid_number(_):
    raise ValueError


def parse_response(raw: object, stage: str) -> dict:
    if not isinstance(raw, str) or len(raw) > 65536:
        raise Hold()
    body = raw.strip()
    if body.startswith("```"):
        fence = re.fullmatch(
            r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```", body, re.DOTALL | re.IGNORECASE
        )
        if not fence:
            raise Hold()
        body = fence[1]
    try:
        parsed = json.loads(body, object_pairs_hook=_pairs, parse_constant=_invalid_number)
        json.dumps(parsed, allow_nan=False, ensure_ascii=False).encode()
    except ValueError, OverflowError, RecursionError:
        raise Hold() from None
    if not isinstance(parsed, dict):
        raise Hold()
    if not parsed and stage in ("article", "question"):
        raise Hold("MODEL_ABSTAINED")
    return parsed


def parse_paper_response(text, *, at_limit=False, six=False):
    """Classify the daily paper response without recording any model-authored text."""
    from pjt03.editorial.checks import SIX_FIELDS, article_fields

    if text is None or (isinstance(text, str) and not text.strip()):
        raise Hold("ARTICLE_OUTPUT_LIMIT" if at_limit else "ARTICLE_EMPTY")
    try:
        parsed = parse_response(text, "article")
    except Hold as exc:
        if exc.reason != "INVALID_OUTPUT":
            raise
        raise Hold("ARTICLE_OUTPUT_LIMIT" if at_limit else "ARTICLE_JSON_INVALID") from None
    expected = SIX_FIELDS if six else article_fields(parsed)
    if (
        "article_format" in parsed
        or parsed.keys() != set(expected)
        or any(
            not isinstance(value, str) or not value.strip() or len(value) > 2000
            for key, value in parsed.items()
            if key != "related_note"
        )
    ):
        raise Hold("ARTICLE_FIELDS_INVALID")
    return parsed
