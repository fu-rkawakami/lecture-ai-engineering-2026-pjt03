"""Bounded public GETs and operator-authorized single release evidence (N01)."""

import json
import re
import socket
import ssl
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from http.client import HTTPException, HTTPSConnection
from ipaddress import ip_address
from threading import Timer
from time import monotonic
from urllib.parse import urlsplit
from xml.etree.ElementTree import ParseError

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from pjt03.adapters.feed_http import RESPONSE_SECONDS, _interrupt
from pjt03.collection.feed import MAX_RSS_BYTES, normalize
from pjt03.common.attribution import PRODUCT_KINDS
from pjt03.common.clock import JST, millis
from pjt03.common.config import Source, digest, encoded
from pjt03.common.diagnostics import record_detail
from pjt03.daily import early
from pjt03.editorial.events import Announcement, Story
from pjt03.run_control.policy import http_failure, retry_after_ms

from .description import description_facts
from .hub_card import card_for, extract
from .types import Invalid, clean_url

_MEDIA = {
    "json": ("application/json",),
    "rss": ("application/rss+xml", "application/xml", "text/xml", "application/atom+xml"),
    "page": ("text/html",),
    "hub_card": ("text/plain", "text/markdown"),
}


def _public_socket(address, timeout, source_address):
    """Pin the checked answer to the socket, preserving HTTPS hostname verification."""
    host, port = address
    answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not answers or source_address is not None or port != 443:
        raise Invalid()
    for family, _, _, _, endpoint in answers:
        ip = ip_address(endpoint[0])
        if (
            family not in (socket.AF_INET, socket.AF_INET6)
            or endpoint[1] != 443
            or not ip.is_global
            or ip.is_multicast
            or ip.is_reserved
            or (ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour or ip.scope_id))
        ):
            raise Invalid()
    family, kind, proto, _, endpoint = answers[0]
    sock = socket.socket(family, kind, proto)
    try:
        sock.settimeout(timeout)
        sock.connect(endpoint)
        return sock
    except Exception:
        sock.close()
        raise


class Refused(Invalid):
    """A refusal applies to the provider, including the other listing order."""

    def __init__(self, status, retry):
        self.failure = http_failure(status)
        self.retry = retry
        super().__init__()

    def apply(self, row, at):
        if self.failure is None or self.failure.block:
            row["blocked"] = True
        try:
            row["next_at"] = max(row.get("next_at", 0), retry_after_ms(self.retry, at))
        except ValueError:
            row["blocked"] = True


def safe_get(url: str, allowed: tuple[str, ...], *, kind: str = "json") -> bytes:
    """One GET only. No credentials, redirects, decompression or environment proxies."""
    if not isinstance(allowed, tuple) or url not in allowed or kind not in _MEDIA:
        record_detail("INVALID_FORMAT")
        raise Invalid()
    try:
        cleaned = clean_url(url)
    except Invalid:
        record_detail("INVALID_FORMAT")
        raise
    if cleaned != url or not url.isascii() or "#" in url:
        record_detail("INVALID_FORMAT")
        raise Invalid()
    target = urlsplit(url)
    if target.scheme != "https" or target.port not in (None, 443) or not target.hostname:
        record_detail("INVALID_FORMAT")
        raise Invalid()
    from pjt03.common.rehearsal import rehearsal

    if io := rehearsal.get():
        snapshot = io.document(url)
        if snapshot is None:
            raise Invalid()
        if not snapshot:
            record_detail("INVALID_FORMAT")
            raise Invalid()
        return snapshot

    conn = HTTPSConnection(target.hostname, timeout=5, context=ssl.create_default_context())
    conn._create_connection = _public_socket
    watch = None
    try:
        conn.connect()
        conn.sock.settimeout(RESPONSE_SECONDS)
        deadline = monotonic() + RESPONSE_SECONDS
        watch = Timer(RESPONSE_SECONDS, _interrupt, args=(conn.sock,))
        watch.start()
        path = (target.path or "/") + ("?" + target.query if target.query else "")
        headers = {"User-Agent": "PJT03/0.1", "Accept": ", ".join(_MEDIA[kind])}
        conn.request("GET", path, headers=headers)
        with conn.getresponse() as response:
            if response.status != 200:
                record_detail("HTTP_STATUS")
                raise Refused(response.status, response.headers.get("Retry-After"))
            if (
                len(response.headers.get_all("Content-Type", [])) != 1
                or response.headers.get_content_type() not in _MEDIA[kind]
                or response.headers.get("Content-Encoding", "identity").lower() != "identity"
                or (response.length or 0) > MAX_RSS_BYTES
            ):
                record_detail("INVALID_FORMAT")
                raise Invalid()
            data = response.read(MAX_RSS_BYTES + 1)
            if monotonic() >= deadline:
                record_detail("TRANSPORT")
                raise Invalid()
            if not data or len(data) > MAX_RSS_BYTES or response.length:
                record_detail("INVALID_FORMAT")
                raise Invalid()
            return data
    except Refused:
        raise
    except Invalid:
        raise
    except OSError, HTTPException:
        record_detail("TRANSPORT")
        raise Invalid() from None
    except ValueError:
        record_detail("INVALID_FORMAT")
        raise Invalid() from None
    finally:
        if watch:
            watch.cancel()
            watch.join()
        conn.close()


@dataclass(frozen=True)
class Primary:
    """An operator-approved source and exact single announcement, never a search result."""

    source: Source
    announcement: Announcement
    kind: str = "rss"


class _Article(HTMLParser):
    """Narrow HTML profile. Ignore all text outside one explicit article."""

    def __init__(self):
        super().__init__()
        self.open = False
        self.done = False
        self.tag = ""
        self.text = []
        self.titles = []
        self.times = []
        self.paragraphs = []

    def handle_starttag(self, tag, attrs):
        if tag == "style" or (
            tag == "link" and "stylesheet" in (dict(attrs).get("rel") or "").lower()
        ):
            raise Invalid()
        if any(name in ("style", "hidden", "aria-hidden") for name, _ in attrs):
            raise Invalid()
        if tag == "article":
            if self.open or self.done:
                raise Invalid()
            self.open = True
        if not self.open:
            return
        if tag in ("template", "noscript", "form"):
            raise Invalid()
        if tag == "time" and dict(attrs).get("datetime"):
            self.times.append(dict(attrs)["datetime"])
        if tag in ("h1", "p"):
            if self.tag:
                raise Invalid()
            self.tag = tag
            self.text = []
        if self.tag and tag in ("script", "style", "iframe"):
            raise Invalid()

    def handle_data(self, data):
        if self.tag:
            self.text.append(data)

    def handle_endtag(self, tag):
        if tag == "article" and self.open:
            if self.tag:
                raise Invalid()
            self.open, self.done = False, True
        if self.tag == tag:
            values = self.titles if tag == "h1" else self.paragraphs
            values.append("".join(self.text))
            self.tag = ""


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise Invalid()
    return obj


class _BlogMetadata(HTMLParser):
    """Only use an explicit publisher description. Never execute script or mine body text."""

    def __init__(self):
        super().__init__()
        self.canonical = []
        self.headings = []
        self.posts = []
        self.target = None
        self.articles = 0

    def handle_starttag(self, tag, attrs):
        if self.target:
            raise Invalid()
        if tag == "article":
            self.articles += 1
        elif tag == "link":
            values = _unique(attrs)
            if values.get("rel") == "canonical":
                self.canonical.append(values.get("href"))
        elif tag == "h1" or (
            tag == "script" and _unique(attrs).get("type") == "application/ld+json"
        ):
            self.target = tag
            self.parts = []

    def handle_data(self, data):
        if self.target:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if not self.target:
            return
        if tag != self.target:
            raise Invalid()
        self.target = None
        content = "".join(self.parts)
        if tag == "h1":
            self.headings.append(" ".join(content.split()))
        else:
            obj = json.loads(content, object_pairs_hook=_unique)
            if not isinstance(obj, dict) or obj.get("@type") not in ("BlogPosting", "Organization"):
                raise Invalid()
            if obj["@type"] == "BlogPosting":
                self.posts.append(obj)


def _cohere_metadata(data, url, issuer):
    doc = _BlogMetadata()
    try:
        doc.feed(data.decode("utf-8"))
        doc.close()
        (post,) = doc.posts
        (heading,) = doc.headings
        title = post["headline"].removesuffix(" | Cohere")
        text = post["description"]
        published = datetime.fromisoformat(post["datePublished"])
        if (
            issuer != "Cohere"
            or doc.target
            or doc.articles != 1
            or doc.canonical != [url]
            or post["@context"] != "https://schema.org"
            or post["mainEntityOfPage"] != {"@type": "WebPage", "@id": url}
            or post["publisher"]["@type"] != "Organization"
            or post["publisher"]["name"] != issuer
            or not title
            or (heading != title and not heading.startswith(title + ": "))
            or not isinstance(text, str)
            or not text.strip()
            or "<" in text
            or not published.tzinfo
        ):
            raise Invalid()
        return title, published, [text]
    except KeyError, ValueError, TypeError, AttributeError, RecursionError, AssertionError:
        raise Invalid() from None


class _ResearchPost(_BlogMetadata):
    """Read only structured article metadata and the linked model identifier."""

    def __init__(self):
        super().__init__()
        self.links = set()
        self.published = []
        self.span = False

    def handle_starttag(self, tag, attrs):
        if (
            self.target == "h1"
            and tag == "span"
            and not self.span
            and set(_unique(attrs)) <= {"class"}
        ):
            self.span = True
            return
        if tag == "a":
            self.links.add(_unique(attrs).get("href"))
        if tag == "meta" and _unique(attrs).get("property") == "article:published_time":
            self.published.append(dict(attrs).get("content"))
        super().handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if self.span:
            if tag != "span":
                raise Invalid()
            self.span = False
            return
        super().handle_endtag(tag)


def _model_facts(model, text, published):
    # Reject changed subjects, qualifications and negations. Omit the vendor's
    # performance superlative. Only normalized facts travel to the editor.
    name = f"{model.product} {model.release}"
    match = re.fullmatch(
        re.escape(name)
        + r" is a ([1-9][0-9]{0,3})-billion-parameter dense multimodal language model"
        + r" that achieves best-in-class agentic and coding performance"
        + r" on a Mac or PC with a single consumer GPU\.",
        text,
    )
    if not match or not model.repository.endswith(f"-{match[1]}B"):
        raise Invalid()
    return [
        f"{model.issuer} announced {name} on {published.date().isoformat()}.",
        f"{name} is a dense multimodal language model with {match[1]} billion parameters ({int(match[1]) * 10}億).",
        f"{model.issuer} describes local use on a Mac or PC with one consumer GPU.",
        f"The tasks highlighted by {model.issuer} are coding and agentic tasks.",
    ]


def _research_metadata(data, url, issuer, model):
    doc = _ResearchPost()
    try:
        doc.feed(data.decode("utf-8"))
        doc.close()
        (post,) = doc.posts
        (heading,) = doc.headings
        (stamp,) = doc.published
        title = post["headline"]
        published = datetime.fromisoformat(stamp)
        text = post["description"]
        if (
            issuer != model.issuer
            or issuer != "Meta"
            or post["mainEntityOfPage"] != url
            or not title.startswith(f"{model.product} {model.release}: ")
            or doc.target
            or doc.canonical != [url]
            or post["@context"] != "https://schema.org"
            or post["url"] != url
            or post["publisher"]["@type"] != "Organization"
            or post["publisher"]["name"] != "Meta AI"
            or post["datePublished"] != stamp
            or not published.tzinfo
            or title != heading
            or not isinstance(text, str)
            or "<" in text
            or not text.strip()
            or model.model not in doc.links
        ):
            raise Invalid()
        return title, published, _model_facts(model, text, published)
    except KeyError, ValueError, TypeError, AttributeError, RecursionError, AssertionError:
        raise Invalid() from None


def _page(data, url=None, issuer=None):
    from .publishers import RESEARCH_POSTS

    if url in RESEARCH_POSTS:
        return _research_metadata(data, url, issuer, RESEARCH_POSTS[url])
    if url and re.fullmatch(r"https://cohere\.com/blog/[a-z0-9-]+", url):
        return _cohere_metadata(data, url, issuer)
    doc = _Article()
    doc.feed(data.decode("utf-8"))
    doc.close()
    if not doc.done or len(doc.titles) != 1 or len(doc.times) != 1:
        raise Invalid()
    return doc.titles[0], datetime.fromisoformat(doc.times[0]), doc.paragraphs


def _field(item, name):
    fields = item.findall(name)
    if len(fields) != 1 or len(fields[0]) or not fields[0].text:
        raise Invalid()
    return fields[0].text.strip()


def _rss(data, url, *, report=False):
    root = ElementTree.fromstring(data, forbid_dtd=True)
    if root.tag != "rss" or root.get("version") != "2.0" or len(root.findall("channel")) != 1:
        raise Invalid()
    matches = [
        row for row in root.findall("channel/item") if row.findtext("link", "").strip() == url
    ]
    if len(matches) != 1 or _field(matches[0], "link") != url:
        raise Invalid()
    item = matches[0]
    facts = description_facts(_field(item, "description"), report=report)
    return _field(item, "title"), parsedate_to_datetime(_field(item, "pubDate")), facts


def early_window(now: datetime) -> bool:
    local = now.astimezone(JST)
    return early.FIRST_RUN <= local < early.LAST.replace(hour=6, minute=45) and (
        local.time() >= early.OPEN or (local.hour, local.minute) < (6, 45)
    )


def protected_domain(url):
    host = (urlsplit(url or "").hostname or "").lower().rstrip(".")
    return any(
        host == site or host.endswith("." + site)
        for site in (
            "arxiv.org",
            "x.com",
            "twitter.com",
            "t.co",
            "facebook.com",
            "instagram.com",
            "threads.net",
            "threads.com",
            "bsky.app",
            "reddit.com",
            "tiktok.com",
            "linkedin.com",
            "mastodon.social",
            "weibo.com",
            "discord.com",
            "t.me",
        )
    )


def resolve(
    primary: Primary,
    now: datetime,
    *,
    purpose: str,
    authorize: Callable[[Primary], bool],
    expected_version: str | None = None,
    get=safe_get,
) -> Story:
    """Re-read under a live grant. authorize reserves the interval before each attempt."""
    source, event, kind = primary.source, primary.announcement, primary.kind
    url = event.official
    if (
        purpose not in ("daily", "early")
        or purpose == "early"
        and (source.source_id not in PRODUCT_KINDS or not early_window(now))
        or not source.permitted(millis(now), now.astimezone(JST).date())
        or source.expires_at is None
        or (
            expected_version is not None
            and (
                not isinstance(expected_version, str)
                or not re.fullmatch(r"[0-9a-f]{64}", expected_version)
            )
        )
        or not source.allow_model_input
        or kind not in ("rss", "page", "hub_card")
        or not (source.allow_body_hash if kind != "rss" else source.allow_description_hash)
        or not all(
            isinstance(x, str) and x.strip() for x in (event.issuer, event.product, event.release)
        )
        or not url
        or clean_url(url) != url
        or clean_url(source.feed_url) != source.feed_url
        or (kind == "page" and source.feed_url != url)
    ):
        raise Invalid()
    for endpoint in (source.feed_url, url):
        if protected_domain(endpoint):
            raise Invalid()
    if kind == "hub_card":
        card = card_for(source.feed_url, event.issuer, event.product)
        if not card.accepts(primary):
            raise Invalid()
    if authorize(primary) is not True:
        raise Invalid()
    data = get(source.feed_url, (source.feed_url,), kind=kind)
    try:
        if kind == "hub_card":
            title, when, content = extract(card, data, now)
        elif kind == "page":
            title, when, content = _page(data, url, event.issuer)
        else:
            title, when, content = _rss(data, url, report=source.source_id == "report")
        published = millis(when)
    except ValueError, ParseError, DefusedXmlException, OverflowError, LookupError:
        raise Invalid() from None
    title = normalize(" ".join(title.split()))
    facts = tuple(normalize(" ".join(row.split())) for row in content if row.strip())
    if (
        not title
        or len(title.encode()) > 512
        or not facts
        or len("\n".join(facts).encode()) > 3200
        or published > millis(now)
        or event.day != when.date()
    ):
        raise Invalid()
    # The pinned card has already matched the exact product and version via
    # card.accepts. A repository may join them without a word boundary.
    if kind != "hub_card":
        for label in (event.product, event.release):
            pattern = r"(?<![a-z0-9])" + re.escape(label) + r"(?![a-z0-9]|\.\d)"
            if not re.search(pattern, title, re.IGNORECASE):
                raise Invalid()
    checksum = evidence_hash(facts)
    version = evidence_version(primary, title, published, checksum)
    if expected_version is not None and version != expected_version:
        raise Invalid()
    return Story(url, title, published, version, facts, event, source, checksum)


def evidence_hash(facts):
    return digest(normalize("\n".join(facts)).encode())


def evidence_version(primary, title, published, checksum):
    event = primary.announcement
    return digest(
        encoded(
            (
                "primary-v1",
                primary.source.fingerprint,
                event.issuer,
                event.product,
                event.change,
                event.release,
                event.official,
                primary.kind,
                title,
                published,
                checksum,
            )
        )
    )
