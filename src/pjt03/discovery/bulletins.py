"""Bounded, publisher-specific feeds. Never use the linked page as evidence."""

import re
from datetime import datetime
from email.utils import parsedate_to_datetime
from xml.etree.ElementTree import ParseError

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from pjt03.collection.feed import MAX_RSS_BYTES
from pjt03.common.clock import millis
from pjt03.common.config import digest, encoded
from pjt03.daily.desk import minute
from pjt03.daily.early import intake_age

from . import cloud_notes as cloud
from .official_probe import _Visible
from .types import Invalid

GCP = "https://docs.cloud.google.com/release-notes"
CF = "https://developers.cloudflare.com/changelog/"
K8S = "https://kubernetes.io/blog/"
FEEDS = {
    "gcp": ("Google Cloud", "https://docs.cloud.google.com/feeds/gcp-release-notes.xml", GCP),
    "workers": ("Cloudflare", CF + "rss/workers-ai.xml", CF + "post/"),
    "gateway": ("Cloudflare", CF + "rss/ai-gateway.xml", CF + "post/"),
    "kubernetes": ("Kubernetes", "https://kubernetes.io/feed.xml", K8S),
}

# A high-recall topic screen. The existing selector still decides course relevance.
_TOPIC = re.compile(
    r"\b(?:ai|llms?|genai|gemini|gpu[s]?|rag|inference|agentic|agents? (?:platform|builder)|"
    r"model (?:garden|armor|serving)|machine learning|embeddings?|dialogflow|antigravity|"
    r"generative|vector search|multimodal|deep learning|a2a|mcp|claude|openai|copilot)\b",
    re.I,
)
_UNSAFE = re.compile(
    r"<\s*(?:script|style|iframe|object|form|input|svg|template|pre|img|video|audio|table)\b|"
    r"\s(?:hidden|style|on[a-z]+)\s*=|<!--|https?://[^<>\s]*@|"
    r"(?:all rights reserved|except where noted|third.party copyright|"
    r"ignore (?:all |the )?previous instructions|\b[\w.+-]+@[\w.-]+\.[a-z]{2,})",
    re.I,
)


def _text(part):
    reader = _Visible()
    reader.feed(part)
    reader.close()
    return " ".join(" ".join(reader.parts).split())


def _safe(html, text):
    return (
        60 <= len(text) <= 2300
        and text.isprintable()
        and not _UNSAFE.search(html)
        and not _UNSAFE.search(text)
        and "<" not in text
        and ">" not in text
    )


def gcp_rows(data: bytes):
    """Use only one h3 section inside one named product. Never borrow its next heading."""
    entries = cloud._entries(
        data, "tag:google.com,2016:gcp-release-notes", FEEDS["gcp"][1], GCP, limit=MAX_RSS_BYTES
    )
    rows = []
    for when, anchor, html in entries:
        index = -1
        for block in re.split(r"<h2\b[^>]*>", html):
            label, sep, body = block.partition("</h2>")
            product = _text(label) if sep else ""
            for section in re.split(r"<h3\b[^>]*>", body if sep else block)[1:]:
                index += 1
                kind, marker, content = section.partition("</h3>")
                text = _text(section)
                eligible = bool(
                    marker
                    and 0 < len(product) <= 100
                    and product.isprintable()
                    and kind in {"Feature", "Announcement", "Change", "Breaking", "Deprecated"}
                    and _safe(section, text)
                    and not _UNSAFE.search(label)
                    and _TOPIC.search(product + " " + text)
                    and len(_text(content)) >= 40
                )
                rows.append(
                    dict(
                        day=when.date().isoformat(),
                        index=index,
                        checksum=digest(encoded(text)),
                        eligible=eligible,
                        when=when.isoformat(),
                        url=GCP + anchor,
                        product=product,
                        title=f"{product} — {kind}",
                        facts=(product, text) if eligible else (),
                    )
                )
    return rows


def _single(node, field):
    (element,) = node.findall(field)
    if len(element) or not element.text:
        raise Invalid()
    return element.text.strip()


def _rss_row(item, name):
    _, _, prefix = FEEDS[name]
    url = _single(item, "link")
    if not url.startswith(prefix) or _single(item, "guid") != url:
        raise Invalid()
    path = url.removeprefix(prefix)
    expect = (
        r"\d{4}/\d{2}/\d{2}/[a-zA-Z0-9-]+/"
        if name == "kubernetes"
        else r"[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*/"
    )
    if not re.fullmatch(expect, path):
        raise Invalid()
    title = _single(item, "title")
    when = parsedate_to_datetime(_single(item, "pubDate"))
    if not when or not when.tzinfo or not title.isprintable() or len(title) > 180:
        raise Invalid()
    raw = _single(item, "description")
    # Only complete opening paragraphs. Never include code samples, captions,
    # author bylines or content below a heading. Do not request embedded URLs.
    facts = []
    while len(facts) < 3 and (match := re.match(r"\s*<p>(.*?)</p>", raw, re.S)):
        fragment = match[1]
        # Preserve inline identifiers, not code samples.
        simple = re.sub(r"<code>(?:@cf/)?[A-Za-z0-9_./:-]{1,100}</code>", "", fragment)
        if re.search(r"\b(?:by|authors?|editors?|contributors?):|<code\b", simple, re.I):
            break
        if not _safe(fragment, _text(fragment)):
            break
        facts.append(_text(fragment))
        raw = raw[match.end() :]
    if not facts or not _safe(title, " ".join([title, *facts])):
        raise Invalid()
    if name == "kubernetes":
        if not _TOPIC.search(" ".join((title, *facts))):
            raise Invalid()
        product = "Kubernetes"
    else:
        product = {"workers": "Workers AI", "gateway": "AI Gateway"}[name]
        if product not in [e.text for e in item.findall("product")]:
            raise Invalid()
    return dict(
        day=when.date().isoformat(),
        when=when.isoformat(),
        url=url,
        product=product,
        title=title,
        facts=(title, *facts),
        eligible=True,
    )


def read(name, data):
    try:
        if name == "gcp":
            return [r for r in gcp_rows(data) if r["eligible"]]
        if name not in FEEDS or len(data) > MAX_RSS_BYTES:
            raise Invalid()
        doc = ElementTree.fromstring(data, forbid_dtd=True)
        if doc.tag != "rss" or len(doc.findall("channel")) != 1 or not doc.findall("channel/item"):
            raise Invalid()
        rows = {}
        for item in doc.findall("channel/item"):
            try:
                row = _rss_row(item, name)
                key = row["url"]
                rows[key] = row if key not in rows else None
            except ValueError, OverflowError, TypeError:
                continue
        return [r for r in rows.values() if r]
    except (ValueError, ParseError, DefusedXmlException, OverflowError, LookupError) as exc:
        raise Invalid() from exc


def identity(row):
    if row["url"].startswith(GCP + "#"):
        return digest(encoded(("gcp-section-v1", row["day"], row["product"], row["checksum"])))
    return digest(encoded(("source", row["url"])))


def fresh(rows, day, now):
    release = millis(minute(day, 7))
    return sorted(
        (
            r
            for r in rows
            if max(release, millis(now)) - intake_age(day)
            <= millis(datetime.fromisoformat(r["when"]))
            <= min(millis(now), release)
        ),
        key=lambda r: (-millis(datetime.fromisoformat(r["when"])), identity(r)),
    )
