"""Pure discovery parsers for Durability Curve, Hugging Face Hub, and web search."""

import re
from datetime import date
from typing import Any

from .types import Hit, Invalid, clean_url

_ISO_DAY_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_HF_SEG_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")
_HUB_SORTS = frozenset({"createdAt", "trendingScore"})
_SOURCING = frozenset({"primary", "secondary"})
_HUB_LIMIT = 20


def _req_str(mapping: dict[str, Any], key: str) -> str:
    """Return a required non-empty stripped string from mapping."""
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise Invalid()
    return value.strip()


def _clean_req_url(mapping: dict[str, Any], key: str) -> str:
    """Validate and return a required HTTPS URL from mapping."""
    raw = mapping.get(key)
    if not isinstance(raw, str):
        raise Invalid()
    return clean_url(raw)


def _iso_day(value: object) -> str:
    """Validate and return a strict YYYY-MM-DD ISO calendar date."""
    if not isinstance(value, str) or not _ISO_DAY_RE.fullmatch(value):
        raise Invalid()
    try:
        date.fromisoformat(value)
    except ValueError:
        raise Invalid() from None
    return value


def durability(data: dict[str, Any]) -> tuple[str, list[Hit]]:
    """Parse a Durability Curve releases.json payload into (data_through, hits)."""
    if not isinstance(data, dict):
        raise Invalid()
    _req_str(data, "title")
    _clean_req_url(data, "url")
    lic = data.get("license")
    if not isinstance(lic, str) or not re.match(r"CC BY 4\.0(?:\s|$)", lic):
        raise Invalid()
    data_through = _iso_day(data.get("data_through"))
    cite_as = _req_str(data, "cite_as")
    releases = data.get("releases")
    if not isinstance(releases, list) or not releases:
        raise Invalid()
    hits: list[Hit] = []
    for rel in releases:
        if not isinstance(rel, dict):
            raise Invalid()
        rel_id = _req_str(rel, "id")
        _req_str(rel, "date")
        raw_day = rel.get("day")
        day = None if raw_day in (None, "") else _iso_day(raw_day)
        lab = _req_str(rel, "lab")
        model = _req_str(rel, "model")
        if not isinstance(rel.get("frontier"), bool) or not isinstance(rel.get("note"), str):
            raise Invalid()
        tags = rel.get("tags")
        if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
            raise Invalid()
        sourcing = rel.get("sourcing")
        if sourcing in (None, ""):
            sourcing = "unknown"
        elif not isinstance(sourcing, str) or sourcing not in _SOURCING:
            raise Invalid()
        raw_source = rel.get("source")
        if raw_source is not None and not isinstance(raw_source, str):
            raise Invalid()
        try:
            url = None if raw_source is None else clean_url(raw_source)
        except Invalid:
            url = None
        hits.append(
            Hit(
                route="durability",
                external_id=rel_id,
                title=model,
                url=url,
                kind=sourcing,
                day=day,
                attribution=cite_as,
                signal=lab,
            )
        )
    return data_through, hits


def hub(data: list[Any], sort: str) -> list[Hit]:
    """Parse up to 20 Hugging Face /api/models entries for an allowed sort key."""
    if not isinstance(sort, str) or sort not in _HUB_SORTS or not isinstance(data, list):
        raise Invalid()
    hits: list[Hit] = []
    for rank, item in enumerate(data[:_HUB_LIMIT], 1):
        if not isinstance(item, dict):
            raise Invalid()
        model_id = item.get("id")
        if not isinstance(model_id, str):
            raise Invalid()
        parts = model_id.split("/")
        if not 1 <= len(parts) <= 2 or not all(_HF_SEG_RE.fullmatch(p) for p in parts):
            raise Invalid()
        url = clean_url(f"https://huggingface.co/{model_id}")
        if item.get("private", False) is not False or item.get("gated", False) is not False:
            continue
        created = item.get("createdAt") or ""
        revision = item.get("sha") or ""
        hits.append(
            Hit(
                route="hf_hub",
                external_id=model_id,
                title=model_id,
                url=url,
                signal=sort,
                rank=rank,
                created_at=created,
                revision=revision,
            )
        )
    return hits


def citations(data: dict[str, Any]) -> list[Hit]:
    """Extract validated url_citation discovery hits from an OpenAI Responses payload."""
    if not isinstance(data, dict) or not isinstance(data.get("output"), list):
        raise Invalid()
    hits: list[Hit] = []
    failed = False
    for item in data["output"]:
        if not isinstance(item, dict) or not isinstance(item.get("type"), str):
            raise Invalid()
        if item["type"] != "message":
            continue
        content = item.get("content")
        if not isinstance(content, list):
            raise Invalid()
        for part in content:
            if not isinstance(part, dict) or not isinstance(part.get("type"), str):
                raise Invalid()
            if part["type"] != "output_text":
                continue
            text = part.get("text")
            annotations = part.get("annotations", [])
            if not isinstance(text, str) or not isinstance(annotations, list):
                raise Invalid()
            for ann in annotations:
                if (
                    isinstance(ann, dict)
                    and isinstance(ann.get("type"), str)
                    and ann["type"] != "url_citation"
                ):
                    continue
                try:
                    if not isinstance(ann, dict) or ann.get("type") != "url_citation":
                        raise Invalid()
                    title = _req_str(ann, "title")
                    url = _clean_req_url(ann, "url")
                    start, end = ann.get("start_index"), ann.get("end_index")
                    if (
                        type(start) is not int
                        or type(end) is not int
                        or not 0 <= start < end <= len(text)
                    ):
                        raise Invalid()
                    hits.append(Hit("web_search", url, title, url, position=(start, end)))
                except Invalid:
                    failed = True
    if failed and not hits:
        raise Invalid()
    return hits
