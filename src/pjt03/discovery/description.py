"""Extract only visible text from a narrow, inert subset of RSS descriptions."""

import html
import re

from .types import Invalid

# The XML parser has already decoded the outer XML layer. Only interpret
# HTML entities inside a formatted description, never in plain RSS text.
_TAG = re.compile(r"<(/?)(p|br|strong|b|em|i|a)([^<>]*)>", re.I | re.ASCII)
_ATTR = re.compile(r"""\s+(href|title)\s*=\s*(?:"[^"<>]*"|'[^'<>]*')""", re.I | re.ASCII)


def _anchor(attrs: str) -> None:
    seen = set()
    pos = 0
    while pos < len(attrs):
        match = _ATTR.match(attrs, pos)
        if not match or match[1].lower() in seen:
            raise Invalid()
        seen.add(match[1].lower())
        pos = match.end()
    if "href" not in seen:
        raise Invalid()


# A leading thumbnail occupies a whole paragraph. Do not interpret attributes
# as source text, follow links, or remove images embedded in claims.
_THUMBNAIL = re.compile(r"\s*<p>\s*<img(?=\s)([^<>]*)>\s*</p>", re.I | re.ASCII)
_IMAGE_ATTR = re.compile(
    r"""\s+(src|width|height|alt|class|style|decoding|loading|fetchpriority)\s*=\s*(?:"[^"<>]*"|'[^'<>]*')""",
    re.I | re.ASCII,
)


def _without_thumbnail(raw: str) -> str:
    image = _THUMBNAIL.match(raw)
    if not image:
        return raw
    attrs = image[1].rstrip().removesuffix("/").rstrip()
    pos = 0
    seen = set()
    while pos < len(attrs):
        match = _IMAGE_ATTR.match(attrs, pos)
        if not match or match[1].lower() in seen:
            raise Invalid()
        seen.add(match[1].lower())
        pos = match.end()
    if "src" not in seen:
        raise Invalid()
    return raw[image.end() :]


def description_facts(raw: str, *, report=False) -> list[str]:
    if not re.search(r"<[!/?a-zA-Z]", raw):
        return [raw]
    if len(raw.encode()) > 16384:
        raise Invalid()
    if report:
        raw = _without_thumbnail(raw)
    stack = []
    # Keep each paragraph addressable as a separate evidence reference.
    facts = []
    parts = []

    def finish():
        text = " ".join("".join(parts).split())
        if "<" in text:
            raise Invalid()
        if text:
            facts.append(text)
        parts.clear()

    pos = 0
    while pos < len(raw):
        start = raw.find("<", pos)
        if start == -1:
            parts.append(html.unescape(raw[pos:]))
            break
        parts.append(html.unescape(raw[pos:start]))
        tag = _TAG.match(raw, start)
        if not tag:
            raise Invalid()
        pos = tag.end()
        closing, name, attrs = tag[1], tag[2].lower(), tag[3].rstrip(" \t\r\n")
        if closing:
            if attrs or not stack or stack.pop() != name:
                raise Invalid()
        elif name == "br":
            if attrs.strip(" \t\r\n") not in ("", "/"):
                raise Invalid()
        else:
            if name == "a":
                _anchor(attrs)
            elif attrs:
                raise Invalid()
            if name in stack or (name == "p" and stack):
                raise Invalid()
            stack.append(name)
        if name == "p":
            finish()
        elif name == "br":
            parts.append(" ")
    finish()
    if stack or not facts:
        raise Invalid()
    return facts
