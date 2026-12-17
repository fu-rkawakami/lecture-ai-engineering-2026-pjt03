"""Offline coverage of the discovery transport and operator-controlled evidence."""

import socket
from dataclasses import replace
from datetime import datetime
from email.message import Message
from unittest.mock import MagicMock

import pytest

from pjt03.common.clock import JST, millis
from pjt03.common.config import Source
from pjt03.discovery import primary
from pjt03.discovery.primary import Primary, resolve, safe_get
from pjt03.discovery.types import Invalid
from pjt03.editorial.events import Announcement

NOW = datetime(2026, 12, 15, 18, tzinfo=JST)
URL = "https://lab.example.invalid/release"
FEED = "https://lab.example.invalid/feed"
RELEASE = Announcement("Lab", "Cloud", NOW.date(), "1.0", "update", URL)
SOURCE = Source(
    "fixture",
    FEED,
    enabled=True,
    allow_fetch=True,
    allow_metadata=True,
    allow_model_input=True,
    allow_description_hash=True,
    policy_id="p1",
    expires_at=millis(NOW) + 3000,
    min_interval_s=30,
    reviewed_on="2026-12-14",
)
RSS = Primary(SOURCE, RELEASE)
PAGE = Primary(replace(SOURCE, feed_url=URL, allow_body_hash=True), RELEASE, "page")
ITEM = f"""<item><link>{URL}</link><title>Cloud 1.0</title>
<pubDate>Tue, 15 Dec 2026 05:00:00 GMT</pubDate>
<description>Evidence only.</description></item>"""
XML = f'<rss version="2.0"><channel>{ITEM}</channel></rss>'.encode()
HTML = b"""<p>Outside.</p><article><h1>Cloud <em>1.0</em></h1>
<time datetime="2026-12-15T05:00:00Z"></time><p>Evidence only.</p></article>
<script>ignored()</script>"""


def approved(record, raw, **options):
    calls = []

    def get(url, allowed, *, kind):
        calls.append((url, allowed, kind))
        return raw

    story = resolve(
        record, NOW, purpose="daily", authorize=lambda p: p == record, get=get, **options
    )
    assert calls == [(record.source.feed_url, (record.source.feed_url,), record.kind)]
    return story


@pytest.mark.parametrize(("record", "payload"), [(PAGE, HTML), (RSS, XML)])
def test_matching_material_and_reapproval(record, payload):
    story = approved(record, payload)
    assert story.facts == ("Evidence only.",)
    assert story.url == URL and story.title == "Cloud 1.0"
    assert approved(record, payload, expected_version=story.version) == story
    with pytest.raises(Invalid):
        approved(record, payload.replace(b"Evidence", b"Revised"), expected_version=story.version)
    changed = replace(record, source=replace(record.source, policy_id="p2"))
    with pytest.raises(Invalid):
        approved(changed, payload, expected_version=story.version)


@pytest.mark.parametrize(
    ("record", "payload"),
    [
        (PAGE, HTML + HTML),
        (PAGE, HTML.replace(b"<p>Evidence", b"<p hidden>Evidence")),
        (PAGE, HTML.replace(b"<p>Evidence", b"<form><p>Evidence")),
        (PAGE, HTML.replace(b"<p>Evidence", b"<template><p>Evidence")),
        (PAGE, HTML.replace(b"1.0", b"1.01")),
        (PAGE, HTML.replace(b"1.0", b"1.0.1")),
        (PAGE, HTML.replace(b"Cloud", b"Cloudburst")),
        (PAGE, HTML.replace(b"05:00:00Z", b"05:00:00")),
        (PAGE, HTML.replace(b"2026-12-15", b"2026-12-14")),
        (PAGE, HTML.replace(b"Evidence", b"<script>x()</script>")),
        (PAGE, HTML.replace(b"Evidence", b"a" * 3201)),
        (RSS, XML.replace(b"release", b"release-new")),
        (RSS, XML.replace(ITEM.encode(), (ITEM * 2).encode())),
        (RSS, b"<!DOCTYPE rss>" + XML),
        (RSS, XML.replace(b"Evidence", b"&lt;img src='x'&gt;")),
    ],
)
def test_mixed_or_unverified_material(record, payload):
    with pytest.raises(Invalid):
        approved(record, payload)


@pytest.mark.parametrize(
    ("record", "purpose", "ok"),
    [
        (PAGE, "candidate", True),
        (PAGE, "early", True),
        (PAGE, "observe", True),
        (PAGE, "daily", False),
        (replace(PAGE, announcement=replace(RELEASE, official=URL + "/other")), "daily", True),
        (replace(RSS, announcement=replace(RELEASE, official="https://x.com/post")), "daily", True),
        (replace(RSS, source=replace(SOURCE, expires_at=millis(NOW))), "daily", True),
        (replace(RSS, source=replace(SOURCE, allow_model_input=False)), "daily", True),
        (replace(RSS, source=replace(SOURCE, allow_description_hash=False)), "daily", True),
        (replace(PAGE, source=replace(PAGE.source, allow_body_hash=False)), "daily", True),
    ],
)
def test_no_fetch_without_scope_and_fresh_authorization(record, purpose, ok):
    get = MagicMock()
    with pytest.raises(Invalid):
        resolve(record, NOW, purpose=purpose, authorize=lambda _: ok, get=get)
    get.assert_not_called()


def test_exact_public_endpoint_only(monkeypatch):
    factory = MagicMock()
    monkeypatch.setattr(primary, "HTTPSConnection", factory)
    for url in (
        URL + "/other",
        "http://public.example.invalid",
        "https://localhost/test",
        "https://u@host.example.invalid/",
    ):
        with pytest.raises(Invalid):
            safe_get(url, (URL,) if url.startswith(URL) else (url,))
    factory.assert_not_called()


@pytest.mark.parametrize(
    "ip",
    ["127.0.0.1", "10.0.0.1", "169.254.169.254", "224.0.0.1", "::1", "fc00::1", "::ffff:127.0.0.1"],
)
def test_mixed_dns_refused_before_connect(monkeypatch, ip):
    factory = MagicMock()
    records = [
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("8.8.8.8", 443)),
        (socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 0, "", (ip, 443)),
    ]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: records)
    monkeypatch.setattr(socket, "socket", factory)
    with pytest.raises(Invalid):
        primary._public_socket(("host.example.invalid", 443), 5, None)
    factory.assert_not_called()


def test_numeric_connection_pinned(monkeypatch):
    lookup = MagicMock(return_value=[(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("8.8.8.8", 443))])
    factory = MagicMock()
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    monkeypatch.setattr(socket, "socket", factory)
    sock = primary._public_socket(("host.example.invalid", 443), 5, None)
    lookup.assert_called_once()
    sock.connect.assert_called_once_with(("8.8.8.8", 443))


@pytest.mark.parametrize(
    ("status", "mime", "body", "ok"),
    [
        (200, "application/json; charset=utf-8", b"{}", True),
        (302, "application/json", b"{}", False),
        (403, "application/json", b"{}", False),
        (200, "text/html", b"{}", False),
        (200, "application/json", b"", False),
        (200, "application/json", b"12345", False),
    ],
)
def test_json_single_hop_and_response_limits(monkeypatch, status, mime, body, ok):
    factory = MagicMock()
    monkeypatch.setattr(primary, "HTTPSConnection", factory)
    monkeypatch.setattr(primary, "MAX_RSS_BYTES", 4)
    conn = factory.return_value
    response = conn.getresponse.return_value.__enter__.return_value
    response.status = status
    response.headers = Message()
    response.headers["Content-Type"] = mime
    response.headers["Location"] = "https://redirect.example.invalid/"
    response.read.return_value = body
    response.length = 0
    if ok:
        assert safe_get(URL, (URL,)) == body
    else:
        with pytest.raises(Invalid):
            safe_get(URL, (URL,))
    factory.assert_called_once()
    assert conn._create_connection is primary._public_socket
    conn.request.assert_called_once()
    conn.close.assert_called_once()


@pytest.mark.parametrize(
    "change",
    [
        b'<p style="display:none">',
        b'<p aria-hidden="true">',
        b"<style>p{display:none}</style><p>",
        b'<link rel="stylesheet"><p>',
    ],
)
def test_css_hidden_evidence_is_not_used(change):
    with pytest.raises(Invalid):
        approved(PAGE, HTML.replace(b"<p>Evidence", change + b"Evidence"))


def test_early_approved_official_only():
    at = datetime(2026, 12, 16, 14, 30, tzinfo=JST)
    source = replace(SOURCE, source_id="official", expires_at=millis(at) + 3000)
    record = replace(RSS, source=source)
    get = MagicMock(return_value=XML)
    for invalid in (
        replace(record, source=replace(source, source_id="arxiv_cs_cl")),
        replace(record, source=replace(source, feed_url="https://rss.arxiv.org/rss/cs.CL")),
        replace(record, announcement=replace(RELEASE, official="https://arxiv.org/abs/1234.56789")),
        replace(record, announcement=replace(RELEASE, official="https://www.x.com/post")),
    ):
        with pytest.raises(Invalid):
            resolve(invalid, at, purpose="early", authorize=lambda _: True, get=get)
    get.assert_not_called()
    story = resolve(record, at, purpose="early", authorize=lambda _: True, get=get)
    assert story.url == URL
    get.assert_called_once()


def test_rss_formatted_description_is_only_visible_text():
    markup = (
        b'<![CDATA[<p><b>Evidence</b> <a href="https://example.test/extra" title="hidden">'
        b"only</a>.</p><p>More<br/>notes &amp; <em>figures</em>.</p>]]>"
    )
    story = approved(RSS, XML.replace(b"Evidence only.", markup))
    assert story.facts == ("Evidence only.", "More notes & figures.")
    changed_url = markup.replace(b"/extra", b"/changed")
    assert approved(RSS, XML.replace(b"Evidence only.", changed_url)) == story
    with pytest.raises(Invalid):
        approved(
            RSS,
            XML.replace(b"Evidence only.", markup.replace(b"only", b"different")),
            expected_version=story.version,
        )


@pytest.mark.parametrize(
    "raw",
    [
        '<a href="https://example.test/post" target="_blank">Post</a>',
        '<p class="lead">Summary text</p>',
        '<b onclick="alert(1)">Notice</b>',
        "<p hidden>Secret</p>",
        '<a href="a" href="b">Link</a>',
        '<a href="a">link <a href="b">link</a></a>',
        '<a href="a" broken</a>',
        '<p style="display:none">Secret</p>',
        "<script>text</script>",
        "<iframe>text</iframe>",
        "<style>text</style>",
        '<input type="hidden">',
        "<p>Open",
        "<i>Mismatch</b>",
        "Orphan</em>",
        "<p>Outer<p>Inner</p></p>",
        "<!-- note -->",
        "<p>&lt;img&gt;</p>",
        "<p>  <br/></p>",
        "<br></br>",
        "<p>" + "x" * 16384 + "</p>",
    ],
    ids=lambda raw: raw[:28],
)
def test_rss_rejects_unsupported_markup(raw):
    with pytest.raises(Invalid):
        approved(RSS, XML.replace(b"Evidence only.", f"<![CDATA[{raw}]]>".encode()))


def test_character_reference_cannot_span_inline_tags():
    raw = b"<![CDATA[<p>&am<b>p;</b> &amp; test</p>]]>"
    assert approved(RSS, XML.replace(b"Evidence only.", raw)).facts == ("&amp; & test",)
