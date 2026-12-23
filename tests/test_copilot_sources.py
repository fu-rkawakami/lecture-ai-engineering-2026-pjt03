"""Fictional model versions and timestamps. No public data or external calls."""

import runpy
from datetime import date, datetime, timedelta

import pytest

from pjt03.common.clock import JST
from pjt03.discovery.types import Invalid
from pjt03.editorial.selection import ROOT

probe = runpy.run_path(str(ROOT / "scripts/check_copilot_sources.py"))
feed = probe["FEED"]
docs = probe["DOCS"]
check = probe["check"]
day = date(2026, 12, 23)
now = datetime(2026, 12, 22, 18, tzinfo=JST)
url = probe["PATH"] + "2026-12-21-claude-opus-99-1-and-claude-haiku-99-1-in-github-copilot/"
hit = dict(
    url=url,
    cited=True,
    reviewable=True,
    verified=False,
    routes=["web_search"],
    reason="EVIDENCE_REQUIRED",
)
entry = f"""<item><link>{url}</link><title>Claude Opus 99.1 and Claude Haiku 99.1 in GitHub Copilot</title>
<pubDate>Mon, 21 Dec 2026 08:00:00 GMT</pubDate><description>Do not use this text.</description></item>"""
note = "[^opus]: Availability depends on the fictional plan."
row = "| Claude Haiku 99.1 | Anthropic | GA |"
body = f"""# Supported AI models in GitHub Copilot
## Supported AI models in Copilot
<div class="ghd-tool rowheaders">
| Model name | Provider | Release status |
| --- | --- | --- |
| Claude Opus 99.1[^opus] | Anthropic | GA |
| | | |
{row}
</div>

{note}
## Plans
{row}
"""


def sources(article=entry, text=body):
    return {
        feed: f'<rss version="2.0"><channel>{article}</channel></rss>'.encode(),
        docs: text.encode(),
    }


def test_one_joint_release_requires_all_rows_footnotes_and_fresh_dates():
    inputs = sources()
    assert check(hit, inputs, day, now) == dict(announcements=1, models=2, with_footnote=1)
    assert inputs == sources()
    assert hit["verified"] is False


@pytest.mark.parametrize(
    "text",
    [
        body.replace("99.1[^opus]", "99.2[^opus]"),
        body.replace("Anthropic", "Example"),
        body.replace("GA", "Preview", 1),
        body.replace(note, ""),
        body.replace(note, note + "\n" + note),
        body.replace(note, "[^opus]: "),
        body.replace(row, row + "\n" + row, 1),
        body.replace(row, "", 1),
        body.replace("[^opus]", "[^opus][^extra]", 1),
        body.replace("## Supported AI models in Copilot", "## Old"),
        body + body,
    ],
)
def test_no_partial_or_ambiguous_match(text):
    with pytest.raises(Invalid):
        check(hit, sources(text=text), day, now)


@pytest.mark.parametrize(
    "article",
    [
        entry + entry,
        entry.replace("Claude Opus", "Claude Sonnet"),
        entry.replace("Mon, 21", "Sun, 20"),
        entry.replace("GMT", ""),
        entry.replace("<title>", f"<link>{url}</link><title>"),
        entry.replace("blog.github.com", "example.org"),
        entry.replace("pubDate", "updated"),
    ],
)
def test_rss_identity_is_exact(article):
    with pytest.raises(Invalid):
        check(hit, sources(article), day, now)


@pytest.mark.parametrize(
    "change",
    [
        {"reviewable": False},
        {"cited": False},
        {"routes": ["hf_hub"]},
        {"verified": True},
        {"reason": "OUTSIDE_WINDOW"},
        {"url": url + "?q=1"},
    ],
)
def test_reject_wrong_input_scope(change):
    with pytest.raises(Invalid):
        check(dict(hit, **change), sources(), day, now)


def test_exact_168_hours_is_valid_but_one_second_older_is_not():
    at_limit = entry.replace("08:00:00", "22:00:00")
    assert check(hit, sources(at_limit), day + timedelta(days=6), now)["models"] == 2
    with pytest.raises(Invalid):
        check(hit, sources(at_limit.replace("22:00:00", "21:59:59")), day + timedelta(days=6), now)


def test_wrong_source_or_timestamp():
    for d, t in [
        (day, now - timedelta(days=2)),
        (day, now + timedelta(days=3)),
        (day + timedelta(days=6), now),
    ]:
        with pytest.raises(Invalid):
            check(hit, sources(), d, t)
    with pytest.raises(Invalid):
        check(hit, {docs: body.encode(), "https://other.invalid/feed": entry.encode()}, day, now)
