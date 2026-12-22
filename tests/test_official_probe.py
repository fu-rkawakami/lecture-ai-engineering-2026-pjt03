import pytest
from test_cloud_notes import feed

from pjt03.discovery import cloud_notes as cloud
from pjt03.discovery.official_probe import PAGES, probe


def sample(text):
    return (
        feed(text)
        .replace(cloud.NAME.encode(), b"bigquery-release-notes")
        .replace(cloud.PAGE.encode(), PAGES["bigquery"].encode())
    )


def test_probe_counts_sections_without_grant_or_body():
    data = sample("<p>AI.GENERATE and Gemini</p><p>Second Gemini update</p>")
    calls = []

    def read(url, allowed, *, kind):
        assert allowed == (url,) and kind == "rss"
        calls.append(url)
        return data

    result = probe("bigquery", read)
    assert calls == ["https://docs.cloud.google.com/feeds/bigquery-release-notes.xml"]
    assert result["days"] == 1 and result["latest"] == "2026-12-18"
    assert result["matches"] == [
        {"day": "2026-12-18", "url": PAGES["bigquery"] + "#December_18_2026"}
    ]
    with pytest.raises(ValueError):
        cloud.entries(data)
    with pytest.raises(ValueError):
        probe("bigquery", lambda *a, **kw: feed())


def test_no_match_in_links():
    data = sample('<p><a href="https://example.invalid/gemini">Guide</a></p>')
    assert probe("bigquery", lambda *a, **kw: data)["matches"] == []


def test_markup_and_spacing_do_not_hide_ai_mentions():
    for text in ["Vertex <b>AI</b>", "Generative&nbsp;AI", "Vertex\nAI"]:
        assert len(probe("bigquery", lambda *a, text=text, **kw: sample(text))["matches"]) == 1
