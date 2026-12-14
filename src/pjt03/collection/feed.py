"""RSS 2.0 -> bounded metadata. Never follow links or persist raw XML."""

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from email.utils import parsedate_to_datetime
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
ARXIV_ID_PART = r"(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Za-z-]+)?/\d{7})"
ARXIV_GUID = re.compile(rf"^oai:arXiv\.org:(?P<paper_id>{ARXIV_ID_PART})v(?P<version>[1-9]\d*)$")
ARXIV_ABS_PATH = re.compile(rf"^/abs/(?P<paper_id>{ARXIV_ID_PART})(?:v(?P<version>[1-9]\d*))?$")
MAX_ITEM_BYTES = 48 * 1024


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


def _is_arxiv_host(url: str) -> bool:
    try:
        host = (urlsplit(url.strip()).hostname or "").lower()
    except ValueError:
        return False
    return host in ("arxiv.org", "arxiv.example.invalid") or host.endswith(
        (".arxiv.org", ".arxiv.example.invalid")
    )


def _is_arxiv_channel(channel, source: Source, entries: list) -> bool:
    if _is_arxiv_host(source.feed_url) or _is_arxiv_host(channel.findtext("link", "")):
        return True
    for entry in entries:
        if entry.find(ARXIV_ANNOUNCE_TYPE) is not None:
            return True
        for guid in entry.findall("guid"):
            if normalize(guid.text or "").lower().startswith("oai:arxiv.org:"):
                return True
    return False


def _parse_arxiv_item(entry, url: str, published: int) -> tuple[str, dict[str, Any]]:
    guids = entry.findall("guid")
    if len(guids) != 1:
        raise ValueError("guid")
    guid_match = ARXIV_GUID.fullmatch(normalize(guids[0].text or ""))
    if guid_match is None:
        raise ValueError("guid")
    paper_id = guid_match.group("paper_id")
    version = guid_match.group("version")

    announces = entry.findall(ARXIV_ANNOUNCE_TYPE)
    if len(announces) != 1:
        raise ValueError("announce_type")
    announce_type = normalize(announces[0].text or "").lower()
    if announce_type not in ARXIV_ANNOUNCE_TYPES:
        raise ValueError("announce_type")

    split = urlsplit(url)
    path_match = ARXIV_ABS_PATH.fullmatch(split.path)
    if path_match is None or path_match.group("paper_id") != paper_id:
        raise ValueError("link")
    link_version = path_match.group("version")
    if link_version is not None and link_version != version:
        raise ValueError("link")
    canonical = urlunsplit((split.scheme, split.netloc, f"/abs/{paper_id}", split.query, ""))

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


def parse_feed(payload: bytes, source: Source, purpose: Purpose, fetched_at: datetime) -> Batch:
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
    if source.feed_kind == "daily":
        try:
            batch.channel_at = instant(channel.findtext("pubDate", ""))
        except ValueError:
            raise InvalidFeed() from None
        if batch.channel_at > millis(fetched_at):
            raise InvalidFeed()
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
    arxiv = _is_arxiv_channel(channel, source, entries)
    seen = set()
    for entry in entries:
        batch.counts["received"] += 1
        try:
            published = instant(entry.findtext("pubDate", ""))
            if published > millis(fetched_at):
                raise ValueError("future")
            url = canonical_url(entry.findtext("link", ""), source.strip_query_keys)
            arxiv_fields: dict[str, Any] = {}
            if arxiv:
                title = normalize(entry.findtext("title", ""))
                categories = sorted(
                    {normalize(c.text or "") for c in entry.findall("category")} - {""}
                )
                if not title or not categories:
                    raise ValueError("missing_required")
                url, arxiv_fields = _parse_arxiv_item(entry, url, published)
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
        if not arxiv:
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
        batch.items.append(item)
    batch.items.sort(key=lambda x: (x["article_id"], x["version_id"]))
    return batch
