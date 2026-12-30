"""Strict completeness check for Cloudflare English RSS descriptions (evaluation only)."""

import re
from collections.abc import Sequence
from dataclasses import dataclass

MAX_INPUT_BYTES = 48 * 1024

PASS = "PASS"
HOLD_INPUT = "HOLD_INPUT"
HOLD_STRUCTURE = "HOLD_STRUCTURE"
HOLD_CHAR = "HOLD_CHAR"
HOLD_MATCH = "HOLD_MATCH"

_CODE_IDENT = re.compile(r"(?:@cf/)?[A-Za-z0-9_./:-]{1,100}")
_ASCII_LETTER = re.compile(r"[A-Za-z]")
_DISALLOWED_CHAR = re.compile(r"[^ -~\t\r\n]")
_RESIDUAL_ENTITY = re.compile(r"&[A-Za-z0-9#]")
_WS_RUN = re.compile(r"[ \t\r\n]+")
_ORDINARY_WS = " \t\r\n"
_ENTITIES = (
    ("&amp;", "&"),
    ("&quot;", '"'),
    ("&apos;", "'"),
    ("&#39;", "'"),
)


@dataclass(frozen=True, slots=True)
class CheckResult:
    passed: bool
    reason: str


def _valid_inputs(
    raw_description: object,
    excerpt_paragraphs: object,
    paired: object,
) -> bool:
    if type(paired) is not bool or not paired:
        return False
    if type(raw_description) is not str or not raw_description:
        return False
    if type(excerpt_paragraphs) not in (tuple, list) or not excerpt_paragraphs:
        return False
    if any(type(p) is not str for p in excerpt_paragraphs):
        return False
    if len(raw_description.encode("utf-8", errors="surrogatepass")) > MAX_INPUT_BYTES:
        return False
    excerpt_bytes = sum(len(p.encode("utf-8", errors="surrogatepass")) for p in excerpt_paragraphs)
    return excerpt_bytes <= MAX_INPUT_BYTES


def _decode_plain_segment(raw_text: str) -> str | None:
    if "<" in raw_text or ">" in raw_text:
        return None
    out: list[str] = []
    pos = 0
    while True:
        amp = raw_text.find("&", pos)
        if amp == -1:
            out.append(raw_text[pos:])
            break
        out.append(raw_text[pos:amp])
        for token, replacement in _ENTITIES:
            if raw_text.startswith(token, amp):
                out.append(replacement)
                pos = amp + len(token)
                break
        else:
            return None
    decoded = "".join(out)
    if "<" in decoded or ">" in decoded or _RESIDUAL_ENTITY.search(decoded):
        return None
    return decoded


def _parse_paragraphs(raw: str) -> list[list[tuple[bool, str]]] | None:
    paragraphs: list[list[tuple[bool, str]]] = []
    pos = 0
    n = len(raw)
    while pos < n:
        while pos < n and raw[pos].isspace():
            pos += 1
        if pos == n:
            break
        if not raw.startswith("<p>", pos):
            return None
        pos += 3
        text_start = pos
        segments: list[tuple[bool, str]] = []
        while True:
            lt = raw.find("<", pos)
            if lt == -1:
                return None
            if raw.startswith("</p>", lt):
                if lt > text_start:
                    segments.append((False, raw[text_start:lt]))
                pos = lt + 4
                break
            if raw.startswith("<code>", lt):
                if lt > text_start:
                    segments.append((False, raw[text_start:lt]))
                code_start = lt + 6
                close_code = raw.find("</code>", code_start)
                if close_code == -1:
                    return None
                code_body = raw[code_start:close_code]
                if _CODE_IDENT.fullmatch(code_body) is None:
                    return None
                segments.append((True, code_body))
                pos = close_code + 7
                text_start = pos
                continue
            if lt + 1 < n and (raw[lt + 1].isalpha() or raw[lt + 1] in "/!?"):
                return None
            pos = lt + 1
        paragraphs.append(segments)

    if not 1 <= len(paragraphs) <= 3:
        return None

    for segments in paragraphs:
        plain_parts = [text for is_code, text in segments if not is_code]
        if not any(part.strip(_ORDINARY_WS) for part in plain_parts):
            return None
        decoded_parts: list[str] = []
        for part in plain_parts:
            if _DISALLOWED_CHAR.search(part):
                break
            decoded = _decode_plain_segment(part)
            if decoded is None:
                break
            decoded_parts.append(decoded)
        else:
            if not any(_ASCII_LETTER.search(decoded) for decoded in decoded_parts):
                return None
    return paragraphs


def _normalize_ws(text: str) -> str:
    return _WS_RUN.sub(" ", text).strip(" ")


def check_rss_description(
    raw_description: str | None,
    excerpt_paragraphs: Sequence[str] | None,
    *,
    paired: bool = True,
) -> CheckResult:
    """Verify raw Cloudflare English RSS description matches excerpt without omission."""
    if not _valid_inputs(raw_description, excerpt_paragraphs, paired):
        return CheckResult(False, HOLD_INPUT)

    assert raw_description is not None and excerpt_paragraphs is not None
    paragraphs = _parse_paragraphs(raw_description)
    if paragraphs is None:
        return CheckResult(False, HOLD_STRUCTURE)

    if _DISALLOWED_CHAR.search(raw_description):
        return CheckResult(False, HOLD_CHAR)
    for paragraph in excerpt_paragraphs:
        if (
            _DISALLOWED_CHAR.search(paragraph)
            or "<" in paragraph
            or ">" in paragraph
            or _RESIDUAL_ENTITY.search(paragraph)
        ):
            return CheckResult(False, HOLD_CHAR)

    normalized_raw: list[str] = []
    for segments in paragraphs:
        pieces: list[str] = []
        for is_code, text in segments:
            if is_code:
                pieces.append(text)
            else:
                decoded = _decode_plain_segment(text)
                if decoded is None:
                    return CheckResult(False, HOLD_CHAR)
                pieces.append(decoded)
        assembled = "".join(pieces)
        if "<" in assembled or ">" in assembled or _RESIDUAL_ENTITY.search(assembled):
            return CheckResult(False, HOLD_CHAR)
        normalized_raw.append(_normalize_ws(assembled))

    normalized_excerpt = [_normalize_ws(paragraph) for paragraph in excerpt_paragraphs]
    if normalized_raw != normalized_excerpt:
        return CheckResult(False, HOLD_MATCH)
    return CheckResult(True, PASS)
