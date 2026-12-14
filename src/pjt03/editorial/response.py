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
