"""Offline tests for strict Cloudflare English RSS description checking."""

import logging
from dataclasses import fields
from xml.sax.saxutils import escape

import pytest

from pjt03.discovery import bulletins
from pjt03.evaluation.rss_description import (
    HOLD_CHAR,
    HOLD_INPUT,
    HOLD_MATCH,
    HOLD_STRUCTURE,
    MAX_INPUT_BYTES,
    PASS,
    CheckResult,
    check_rss_description,
)

P1 = "Fictional runtime update one adds synthetic batching for evaluation testing."
P2 = "Fictional rollout note two limits synthetic access to approved workspaces only."
P3 = "Fictional billing note three describes synthetic quota changes for evaluation."
P4 = "Fictional extra note four appends synthetic details outside the excerpt limit."


def _rss(feed: str, desc: str) -> bytes:
    product = "Workers AI" if feed == "workers" else "AI Gateway"
    url = "https://developers.cloudflare.com/changelog/post/synthetic-release/"
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0"><channel><title>Synthetic</title><item>'
        "<title>Synthetic release update</title>"
        f"<link>{url}</link><guid>{url}</guid>"
        "<pubDate>Mon, 01 Jun 2026 09:00:00 +0000</pubDate>"
        f"<product>{product}</product>"
        f"<description>{escape(desc)}</description>"
        "</item></channel></rss>"
    )
    return xml.encode("utf-8")


@pytest.mark.parametrize(
    ("raw", "excerpt"),
    [
        (f"<p>{P1}</p>", (P1,)),
        (f" \t\r\n<p>  {P1}\t\n</p>\r\n<p>{P2}</p> ", [P1, f" {P2}\t"]),
        (f"<p>{P1}</p><p>{P2}</p><p>{P3}</p>", (P1, P2, P3)),
        ("<p>Use <code>a</code> now</p>", ("Use a now",)),
        (
            f"<p>Use <code>{'a' * 100}</code> now</p>",
            (f"Use {'a' * 100} now",),
        ),
        ("<p>Use <code>@cf/a</code> now</p>", ("Use @cf/a now",)),
        (
            f"<p>Use <code>@cf/{'b' * 100}</code> now</p>",
            (f"Use @cf/{'b' * 100} now",),
        ),
        (
            "<p>Models <code>@cf/org_1.2/a:b-c</code> and <code>m_1</code> run</p>",
            ("Models @cf/org_1.2/a:b-c and m_1 run",),
        ),
        ("<p>Use<code>id</code>now</p>", ("Useidnow",)),
        (
            "<p>A &amp; B say &quot;hi&quot; it&apos;s don&#39;t stop &amp;</p>",
            ("A & B say \"hi\" it's don't stop &",),
        ),
        (
            "<p>" + "x" * (MAX_INPUT_BYTES - 7) + "</p>",
            ("x" * (MAX_INPUT_BYTES - 7),),
        ),
    ],
)
def test_pass_cases(raw: str, excerpt: tuple[str, ...] | list[str]) -> None:
    assert check_rss_description(raw, excerpt) == CheckResult(True, PASS)


@pytest.mark.parametrize(
    ("raw", "excerpt", "paired"),
    [
        (f"<p>{P1}</p>", (P1,), False),
        (f"<p>{P1}</p>", (P1,), 1),
        (None, (P1,), True),
        ("", (P1,), True),
        (b"<p>x</p>", (P1,), True),
        (f"<p>{P1}</p>", None, True),
        (f"<p>{P1}</p>", (), True),
        (f"<p>{P1}</p>", [], True),
        (f"<p>{P1}</p>", P1, True),
        (f"<p>{P1}</p>", ("ok", 1), True),
        ("<p>" + "x" * (MAX_INPUT_BYTES - 6) + "</p>", ("ok",), True),
        ("<p>ok</p>", ("x" * (MAX_INPUT_BYTES + 1),), True),
        ("<p>ok</p>", ("x" * MAX_INPUT_BYTES, "y"), True),
    ],
)
def test_hold_input(raw: object, excerpt: object, paired: object) -> None:
    assert check_rss_description(raw, excerpt, paired=paired) == CheckResult(False, HOLD_INPUT)


@pytest.mark.parametrize(
    "raw",
    [
        '<p class="lead">Hello world</p>',
        "<p >Hello world</p>",
        '<p>Use <code class="id">a</code> now</p>',
        "<p>Hello world</p >",
        '<p>See <a href="https://example.invalid">docs</a> now</p>',
        '<p>See <img src="x.png"> now</p>',
        "<p><figure>Chart</figure> now</p>",
        "<p>Hello</p><h2>Details</h2>",
        "<blockquote>Quote</blockquote>",
        "<p><script>alert(1)</script> Hello</p>",
        "<p>Hello <!-- note --></p>",
        "<p>Hello <span>world</span></p>",
        "<p>Hello<br>world</p>",
        "<P>Hello world</P>",
        "<p>Use <CODE>a</CODE> now</p>",
        "<p>Outer <p>inner</p> tail</p>",
        "<p>Use <code><code>a</code></code> now</p>",
        "<p>Unclosed paragraph",
        "<p>First <p>Second</p>",
        "<p>Use <code>a</p>",
        "<p>Hello</p></p>",
        "<p>Hello</code></p>",
        f"<p>{P1}</p><p>{P2}</p><p>{P3}</p><p>{P4}</p>",
        "   \t\r\n  ",
        "prefix <p>Hello</p>",
        "<p>Hello</p> middle <p>World</p>",
        "<p>Hello</p> suffix",
        "<p></p>",
        "<p> \t\r\n </p>",
        "<p>Use <code>curl -X POST https://example.invalid</code> now</p>",
        "<p><pre>print(1)</pre> Hello</p>",
        "<p>Use <code></code> now</p>",
        "<p>Use <code>@cf/</code> now</p>",
        f"<p>Use <code>{'a' * 101}</code> now</p>",
        f"<p>Use <code>@cf/{'b' * 101}</code> now</p>",
        "<p>Use <code> @cf/a </code> now</p>",
        "<p>Use <code>@other/a</code> now</p>",
        "<p><code>@cf/a</code></p>",
        "<p><code>@cf/a</code>.</p>",
        "<p>12345</p>",
        "<p>&amp;</p>",
    ],
)
def test_hold_structure(raw: str) -> None:
    assert check_rss_description(raw, ("placeholder",)) == CheckResult(False, HOLD_STRUCTURE)


@pytest.mark.parametrize(
    ("raw", "excerpt"),
    [
        ("<p>Hello\x00world</p>", ("Hello world",)),
        ("<p>Hello\x0bworld</p>", ("Hello world",)),
        ("<p>Hello\x0cworld</p>", ("Hello world",)),
        ("<p>Hello\x7fworld</p>", ("Hello world",)),
        ("<p>Hello\u00a0world</p>", ("Hello world",)),
        ("<p>Hello\u200bworld</p>", ("Hello world",)),
        ("<p>Hello\ufffdworld</p>", ("Hello world",)),
        ("<p>日本語</p>", ("Hello",)),
        ("<p>It’s live — now</p>", ("It's live",)),
        ("<p>Bad\ud800char</p>", ("Bad",)),
        ("<p>Hello world</p>", ("Hello\x00world",)),
        ("<p>Hello world</p>", ("Hello\x0bworld",)),
        ("<p>Hello world</p>", ("Hello\u00a0world",)),
        ("<p>Hello world</p>", ("Hello\u200bworld",)),
        ("<p>Hello world</p>", ("Hello\ufffdworld",)),
        ("<p>Hello world</p>", ("日本語",)),
        ("<p>Hello world</p>", ("Bad\ud800char",)),
        ("<p>A & B</p>", ("A & B",)),
        ("<p>A &amp B</p>", ("A & B",)),
        ("<p>A &AMP; B</p>", ("A & B",)),
        ("<p>A &lt; B</p>", ("A < B",)),
        ("<p>A &gt; B</p>", ("A > B",)),
        ("<p>A &nbsp; B</p>", ("A B",)),
        ("<p>A &mdash; B</p>", ("A - B",)),
        ("<p>It&#x27;s live</p>", ("It's live",)),
        ("<p>It&#039;s live</p>", ("It's live",)),
        ("<p>Use &amp;amp; now</p>", ("Use &amp; now",)),
        ("<p>Use &amp;lt;b&amp;gt; now</p>", ("Use &lt;b&gt; now",)),
        ("<p>Use &amp;#39; now</p>", ("Use &#39; now",)),
        ("<p>R&amp;D release</p>", ("R&D release",)),
        ("<p>Use &amp;<code>foo</code> now</p>", ("Use &foo now",)),
        ("<p>Check a < b</p>", ("Check a < b",)),
        ("<p>Check a > b</p>", ("Check a > b",)),
        ("<p>Hello world</p>", ("<b>Hello</b>",)),
        ("<p>Hello world</p>", ("Hello < world",)),
        ("<p>Hello world</p>", ("Hello &amp; world",)),
        ("<p>Hello world</p>", ("&lt;b&gt;",)),
    ],
)
def test_hold_char(raw: str, excerpt: tuple[str, ...]) -> None:
    assert check_rss_description(raw, excerpt) == CheckResult(False, HOLD_CHAR)


@pytest.mark.parametrize(
    ("raw", "excerpt"),
    [
        (f"<p>{P1}</p><p>{P2}</p>", (P1,)),
        (f"<p>{P1}</p>", (P1, P2)),
        (f"<p>{P1}</p><p>{P2}</p>", (f"{P1} {P2}",)),
        (f"<p>{P1}</p><p>{P2}</p>", (P2, P1)),
        ("<p>Available now. Enterprise only.</p>", ("Available now.",)),
        ("<p>Alpha &amp; beta.</p>", ("Alpha beta.",)),
        ("<p>Available now.</p>", ("Available now",)),
        ("<p>Use <code>@cf/a</code>.</p>", ("Use @cf/a .",)),
    ],
)
def test_hold_match(raw: str, excerpt: tuple[str, ...]) -> None:
    assert check_rss_description(raw, excerpt) == CheckResult(False, HOLD_MATCH)


@pytest.mark.parametrize(
    ("raw", "excerpt", "paired", "expected"),
    [
        ("<p><a>日本語</a></p>", ("mismatch",), False, HOLD_INPUT),
        ("x" * (MAX_INPUT_BYTES + 1) + "<a>日本語</a>", ("mismatch",), True, HOLD_INPUT),
        (f"<p>{P1}</p><p>{P2}</p><p>{P3}</p><p>日本語</p>", ("mismatch",), True, HOLD_STRUCTURE),
        ("<p><a>link</a> &mdash; note</p>", ("mismatch",), True, HOLD_STRUCTURE),
        ("<p>日本語 <code>@cf/</code></p>", ("mismatch",), True, HOLD_STRUCTURE),
        ("<p>日本語</p><p><code>@cf/a</code></p>", ("mismatch",), True, HOLD_STRUCTURE),
        ("<p>日本語</p>", ("mismatch",), True, HOLD_CHAR),
        ("<p>Use &amp;lt;b&amp;gt; now</p>", ("mismatch",), True, HOLD_CHAR),
    ],
)
def test_priority_order(raw: str, excerpt: tuple[str, ...], paired: bool, expected: str) -> None:
    assert check_rss_description(raw, excerpt, paired=paired) == CheckResult(False, expected)


@pytest.mark.parametrize(
    ("feed", "desc", "expected"),
    [
        (
            "workers",
            (
                f"<p>{P1} Uses <code>@cf/model-1</code> &amp; &quot;fast&quot; "
                "it&apos;s don&#39;t pause</p>"
            ),
            PASS,
        ),
        ("gateway", f"<p>{P1}</p><p>{P2}</p>", PASS),
        (
            "workers",
            f"<p>{P1}</p><p>Example <code>curl -X POST https://example.invalid</code> here.</p>",
            HOLD_STRUCTURE,
        ),
        ("workers", f"<p>{P1}</p><p>{P2}</p><p>{P3}</p><p>{P4}</p>", HOLD_STRUCTURE),
        ("workers", f"<p>{P1}</p><h2>Limits</h2><p>{P2}</p>", HOLD_STRUCTURE),
        ("workers", f'<p>{P1} <a href="https://example.invalid">docs</a></p>', HOLD_STRUCTURE),
        ("workers", f"<p>{P1} <p>{P2}</p> tail text.</p>", HOLD_STRUCTURE),
        ("workers", f"<p>{P1} &amp;lt;script&amp;gt; literal text.</p>", HOLD_CHAR),
        ("workers", f"<p>{P1} Uses <code>@cf/model-1</code>.</p>", HOLD_MATCH),
        ("workers", f"<p><script>alert(1)</script> {P1}</p>", HOLD_INPUT),
    ],
)
def test_with_bulletins_read(
    feed: str,
    desc: str,
    expected: str,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    rows = bulletins.read(feed, _rss(feed, desc))
    with caplog.at_level(logging.DEBUG):
        if rows:
            excerpt = rows[0]["facts"][1:]
            result = check_rss_description(desc, excerpt)
        else:
            result = check_rss_description(desc, None, paired=False)
    assert result == CheckResult(expected == PASS, expected)
    assert [f.name for f in fields(result)] == ["passed", "reason"]
    assert capsys.readouterr() == ("", "")
    assert caplog.text == ""


def test_read_empty_excerpt_and_truncated_condition() -> None:
    desc = f"<p>{P1}</p><p>{P2}</p>"
    rows = bulletins.read("workers", _rss("workers", desc))
    assert check_rss_description(desc, ()) == CheckResult(False, HOLD_INPUT)
    assert check_rss_description(desc, rows[0]["facts"][1:2]) == CheckResult(False, HOLD_MATCH)
