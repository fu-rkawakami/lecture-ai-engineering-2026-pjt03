"""RSS 2.0 -> bounded metadata. Never follow links or persist raw XML."""

import re
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from email.utils import parsedate_to_datetime
from types import MappingProxyType
from typing import Any
from urllib.parse import unquote_plus, urlsplit, urlunsplit
from xml.etree.ElementTree import ParseError

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from pjt03.common.clock import (
    CANDIDATE_END,
    CANDIDATE_START,
    OBSERVE_AFTER,
    OBSERVE_THROUGH,
    millis,
    utc,
)
from pjt03.common.config import ConfigError, Purpose, Source, digest, encoded

MAX_RSS_BYTES = 4 * 1024 * 1024
CONTENT = "{http://purl.org/rss/1.0/modules/content/}encoded"
ARXIV_ANNOUNCE_TYPE = "{http://arxiv.org/schemas/atom}announce_type"
ARXIV_ANNOUNCE_TYPES = frozenset({"new", "replace", "cross", "replace-cross"})
ARXIV_LINK_HOSTS = {
    "rss.arxiv.org": "arxiv.org",
    "rss.arxiv.example.invalid": "arxiv.example.invalid",
}
ARXIV_ID_PART = r"(?:[0-9]{4}\.[0-9]{4,5}|[a-z-]+(?:\.[A-Za-z-]+)?/[0-9]{7})"
ARXIV_GUID = re.compile(
    rf"^oai:arXiv\.org:(?P<paper_id>{ARXIV_ID_PART})v(?P<version>[1-9][0-9]*)$",
    re.ASCII,
)
ARXIV_ABS_PATH = re.compile(
    rf"^/abs/(?P<paper_id>{ARXIV_ID_PART})(?:v(?P<version>[1-9][0-9]*))?$",
    re.ASCII,
)
MAX_ITEM_BYTES = 48 * 1024
_HEX64 = re.compile(r"[0-9a-f]{64}", re.ASCII)
_MATERIAL_REF_KEYS = frozenset({"material_id", "kind", "captured_at", "policy_id"})


class InvalidFeed(ValueError):
    pass


def canonical_url(url: str, strip_keys: tuple[str, ...]) -> str:
    url = url.strip()
    if not url or re.search(r"[\x00-\x20\x7f\\]", url):
        raise ValueError("url")
    split = urlsplit(url)
    if split.scheme not in ("http", "https") or not split.hostname or split.username is not None:
        raise ValueError("url")
    host = split.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    port = split.port
    if port is not None and port != {"http": 80, "https": 443}[split.scheme]:
        host += f":{port}"
    query = "&".join(
        pair
        for pair in split.query.split("&")
        if unquote_plus(pair.partition("=")[0]) not in strip_keys
    )
    return urlunsplit((split.scheme, host, split.path, query, ""))


def normalize(text: str) -> str:
    return unicodedata.normalize("NFC", text.strip())


def instant(text: str) -> int:
    try:
        return millis(utc(parsedate_to_datetime(text)))
    except (ValueError, TypeError, OverflowError, IndexError) as exc:
        raise ValueError("date") from exc


def in_window(purpose: Purpose, when: int) -> bool:
    if purpose == "dev":
        return when <= millis(OBSERVE_AFTER)
    if purpose == "observe":
        return millis(OBSERVE_AFTER) < when <= millis(OBSERVE_THROUGH)
    if purpose == "candidate":
        return millis(CANDIDATE_START) <= when < millis(CANDIDATE_END)
    raise ConfigError("PURPOSE_DENIED")


def hashes(item, source: Source) -> dict[str, str]:
    """Comparison only. No digest without independent permission for that field."""
    result = {}
    for allowed, tag, name in (
        (source.allow_description_hash, "description", "description_sha256"),
        (source.allow_body_hash, CONTENT, "body_sha256"),
    ):
        if not allowed:
            continue
        elements = item.findall(tag)
        if len(elements) != 1 or len(elements[0]):
            continue
        # XML's line ending normalization + NFC. Preserve HTML and interior whitespace.
        value = normalize((elements[0].text or "").replace("\r\n", "\n").replace("\r", "\n"))
        if value:
            result[name] = digest(value.encode())
    if result:
        result["hash_format"] = "rss-text-nfc-v1"
    return result


def zero_counts() -> dict[str, int]:
    return dict(received=0, outside=0, held=0, duplicate=0, created=0, updated=0, known=0)


def version_id(
    article_id: str,
    title: str,
    published_at: int,
    categories: list[str],
    source_version: str | None = None,
) -> str:
    payload: list[Any] = [article_id, title, published_at, categories]
    if source_version is not None:
        payload.append(source_version)
    return digest(encoded(payload))


def _arxiv_link_host(source: Source) -> str | None:
    try:
        host = (urlsplit(source.feed_url.strip()).hostname or "").lower()
    except ValueError:
        return None
    return ARXIV_LINK_HOSTS.get(host)


def _singleton_text(element, tag: str) -> str:
    elements = element.findall(tag)
    if len(elements) != 1:
        raise ValueError(tag)
    return elements[0].text or ""


def _parse_arxiv_item(
    entry, url: str, published: int, link_host: str
) -> tuple[str, dict[str, Any]]:
    guid_match = ARXIV_GUID.fullmatch(normalize(_singleton_text(entry, "guid")))
    if guid_match is None:
        raise ValueError("guid")
    paper_id = guid_match.group("paper_id")
    version = guid_match.group("version")

    announce_type = normalize(_singleton_text(entry, ARXIV_ANNOUNCE_TYPE)).lower()
    if announce_type not in ARXIV_ANNOUNCE_TYPES:
        raise ValueError("announce_type")

    split = urlsplit(url)
    if split.scheme != "https" or split.netloc != link_host:
        raise ValueError("link")
    path_match = ARXIV_ABS_PATH.fullmatch(split.path)
    if path_match is None or path_match.group("paper_id") != paper_id:
        raise ValueError("link")
    link_version = path_match.group("version")
    if link_version is not None and link_version != version:
        raise ValueError("link")
    canonical = urlunsplit(("https", link_host, f"/abs/{paper_id}", split.query, ""))

    extra: dict[str, Any] = {
        "source_version": f"v{version}",
        "announce_type": announce_type,
        "date_kind": (
            "updated"
            if announce_type in ("replace", "replace-cross")
            else ("cross" if announce_type == "cross" else "published")
        ),
    }
    if extra["date_kind"] == "updated":
        extra["updated_at"] = published
    return canonical, extra


@dataclass(frozen=True, repr=False)
class RawDescription:
    """Transient view of an accepted item's XML <description>. Never log or persist."""

    text: str | None
    count: int
    has_children: bool
    attrs: tuple[tuple[str, str], ...] = ()

    def __repr__(self) -> str:
        return f"RawDescription(count={self.count}, has_children={self.has_children})"


def _raw_description(entry) -> RawDescription:
    elements = entry.findall("description")
    if len(elements) != 1:
        return RawDescription(text=None, count=len(elements), has_children=False)
    elem = elements[0]
    has_children = bool(len(elem))
    return RawDescription(
        text=None if has_children else (elem.text or ""),
        count=1,
        has_children=has_children,
        attrs=tuple(sorted(elem.attrib.items())),
    )


def validate_material_ref(ref: object) -> dict[str, Any]:
    if not isinstance(ref, Mapping) or set(ref) != _MATERIAL_REF_KEYS:
        raise ValueError("material_ref")
    mid = ref["material_id"]
    kind = ref["kind"]
    captured_at = ref["captured_at"]
    policy_id = ref["policy_id"]
    if (
        type(mid) is not str
        or not _HEX64.fullmatch(mid)
        or kind != "description"
        or type(captured_at) is not int
        or captured_at <= 0
        or type(policy_id) is not str
        or not policy_id
        or policy_id != policy_id.strip()
        or len(policy_id) > 128
        or any(ord(c) < 32 or ord(c) == 127 for c in policy_id)
    ):
        raise ValueError("material_ref")
    return {
        "material_id": mid,
        "kind": kind,
        "captured_at": captured_at,
        "policy_id": policy_id,
    }


@dataclass
class Batch:
    items: list[dict] = field(default_factory=list)
    url_hashes: set[str] = field(default_factory=set)
    counts: dict[str, int] = field(default_factory=zero_counts)
    oldest_at: int | None = None
    newest_at: int | None = None
    channel_at: int | None = None
    channel_built_at: int | None = None
    uncertain: bool = False
    issue_weekdays: tuple[int, ...] = tuple(range(7))
    published: dict[str, int] = field(default_factory=dict)


def parse_feed(
    payload: bytes,
    source: Source,
    purpose: Purpose,
    fetched_at: datetime,
    *,
    on_description: Callable[[Mapping[str, Any], RawDescription, int | None], dict[str, Any] | None]
    | None = None,
) -> Batch:
    if on_description is not None and purpose != "observe":
        raise ConfigError("PURPOSE_DENIED")
    if not payload or len(payload) > MAX_RSS_BYTES:
        raise InvalidFeed()
    try:
        root = ElementTree.fromstring(
            payload, forbid_dtd=True, forbid_entities=True, forbid_external=True
        )
    except DefusedXmlException, ParseError, ValueError, LookupError:
        raise InvalidFeed() from None
    channels = root.findall("channel")
    if root.tag != "rss" or len(channels) != 1:
        raise InvalidFeed()
    channel = channels[0]
    batch = Batch(issue_weekdays=source.issue_weekdays)
    arxiv_link_host = _arxiv_link_host(source)
    if source.feed_kind == "daily":
        try:
            raw_pub = (
                _singleton_text(channel, "pubDate")
                if arxiv_link_host is not None
                else channel.findtext("pubDate", "")
            )
            batch.channel_at = instant(raw_pub)
        except ValueError:
            raise InvalidFeed() from None
        if batch.channel_at > millis(fetched_at):
            raise InvalidFeed()
    if arxiv_link_host is not None:
        built = channel.findall("lastBuildDate")
        if len(built) > 1:
            raise InvalidFeed()
        if built:
            try:
                batch.channel_built_at = instant(built[0].text or "")
            except ValueError:
                raise InvalidFeed() from None
            if batch.channel_built_at > millis(fetched_at):
                raise InvalidFeed()
    entries = channel.findall("item")
    seen = set()
    for entry in entries:
        batch.counts["received"] += 1
        try:
            if arxiv_link_host is not None:
                published = instant(_singleton_text(entry, "pubDate"))
                if published > millis(fetched_at):
                    raise ValueError("future")
                url = canonical_url(_singleton_text(entry, "link"), source.strip_query_keys)
                title = normalize(_singleton_text(entry, "title"))
                categories = sorted(
                    {normalize(c.text or "") for c in entry.findall("category")} - {""}
                )
                if not title or not categories:
                    raise ValueError("missing_required")
                url, arxiv_fields = _parse_arxiv_item(entry, url, published, arxiv_link_host)
            else:
                published = instant(entry.findtext("pubDate", ""))
                if published > millis(fetched_at):
                    raise ValueError("future")
                url = canonical_url(entry.findtext("link", ""), source.strip_query_keys)
                arxiv_fields = {}
            aid = digest(url.encode())
        except ValueError:
            batch.counts["held"] += 1
            batch.uncertain = True
            continue
        batch.url_hashes.add(aid)
        batch.published[aid] = max(published, batch.published.get(aid, published))
        batch.oldest_at = published if batch.oldest_at is None else min(batch.oldest_at, published)
        batch.newest_at = published if batch.newest_at is None else max(batch.newest_at, published)
        if not in_window(purpose, published):
            batch.counts["outside"] += 1
            continue
        if arxiv_link_host is None:
            title = normalize(entry.findtext("title", ""))
            categories = sorted({normalize(c.text or "") for c in entry.findall("category")} - {""})
        vid = version_id(aid, title, published, categories, arxiv_fields.get("source_version"))
        if (aid, vid) in seen:
            batch.counts["duplicate"] += 1
            continue
        item = dict(
            article_id=aid,
            version_id=vid,
            canonical_url=url,
            title=title,
            published_at=published,
            categories=categories,
            **arxiv_fields,
            **hashes(entry, source),
        )
        if not title or len(encoded(item)) > MAX_ITEM_BYTES:
            batch.counts["held"] += 1
            batch.uncertain = True
            continue
        seen.add((aid, vid))
        if on_description is not None:
            raw_desc = (
                _raw_description(entry)
                if arxiv_link_host is not None
                else RawDescription(text=None, count=0, has_children=False)
            )
            ref = on_description(MappingProxyType(item), raw_desc, batch.channel_at)
            if ref is not None:
                validated_ref = validate_material_ref(ref)
                if len(encoded({**item, "material": validated_ref})) > MAX_ITEM_BYTES:
                    raise ValueError("material_ref")
                item["material"] = validated_ref
        batch.items.append(item)
    batch.items.sort(key=lambda x: (x["article_id"], x["version_id"]))
    return batch
