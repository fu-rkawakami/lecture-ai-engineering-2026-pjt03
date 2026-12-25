"""Tests for joining drafted events to canonical source IDs without guessing."""

import pytest

from pjt03.common.config import digest
from pjt03.daily.source_links import lookup, reached


def _board(*, search_status="DONE", **extra):
    return {"view": {"routes": [{"id": "web_search", "status": search_status}]}, **extra}


def _feed(route, key):
    return f"{route}.{digest(key.encode())[:16]}"


def test_paper_paired_languages_and_empty_snapshot():
    board = _board(paper_search={"p1": ["ja", "en"], "p2": ["ja", "ja"], "p3": ["en"]})
    assert lookup(board, "p1", None) == ["arxiv", "web_search.en", "web_search.ja"]
    assert lookup(board, "p2", None) == ["arxiv", "web_search.ja"]
    assert lookup(board, "p3", None) == ["arxiv", "web_search.en"]
    assert lookup(board, "p4", None) == ["arxiv"]
    assert lookup(_board(paper_search={}), "p4", None) == ["arxiv"]
    assert lookup(_board(paper_search={"p1": ["fr"]}), "p1", None) is None
    assert lookup(_board(paper_search={"p1": "ja"}), "p1", None) is None
    assert lookup(_board(paper_search={"p1": None}), "p1", None) is None
    assert lookup(_board(paper_search=[]), "p1", None) is None


@pytest.mark.parametrize("status", ["DONE", "EMPTY", "PARTIAL", "HELD", "PENDING"])
def test_paper_missing_snapshot_fails_closed_when_search_enabled(status):
    assert lookup(_board(search_status=status), "p1", None) is None


def test_paper_without_snapshot_when_search_disabled_or_legacy():
    assert lookup(_board(search_status="DISABLED"), "p1", None) == ["arxiv"]
    no_search = {"view": {"routes": [{"id": "arxiv", "status": "DONE"}]}}
    assert lookup(no_search, "p1", None) == ["arxiv"]
    assert lookup({}, "p1", None) is None


def test_release_fixed_and_dynamic_sources():
    board = _board()
    assert lookup(board, "c1", {"routes": ["cloud_notes"]}) == ["cloud_notes"]
    for name in ("gcp", "workers", "gateway", "kubernetes"):
        assert lookup(board, f"b-{name}", {"bulletin": name, "routes": ["bulletin"]}) == [
            f"bulletin.{name}"
        ]
        assert lookup(board, f"b-{name}", {"bulletin": name}) == [f"bulletin.{name}"]
    assert lookup(board, "b1", {"bulletin": "unknown", "routes": ["bulletin"]}) is None
    assert lookup(board, "b1", {"routes": ["bulletin"]}) is None
    assert lookup(board, "d1", {"routes": ["durability"]}) == ["durability"]
    assert lookup(board, "h1", {"routes": ["hf_hub"]}) == ["hf_hub"]
    official = _feed("official_rss", "rule-1")
    report = _feed("report_rss", "rule-2")
    assert lookup(
        board,
        "o1",
        {"routes": ["official_rss"], "rule_id": "grant"},
        rules={"grant": {"feed": "rule-1"}},
    ) == [official]
    assert lookup(
        board,
        "r1",
        {"routes": ["report_rss"], "rule_id": "grant"},
        rules={"grant": {"feed": "rule-2"}},
    ) == [report]
    assert lookup(board, "o1", {"routes": ["official_rss"]}) is None
    assert lookup(board, "r1", {"routes": ["report_rss"], "rule_id": ""}) is None
    assert lookup(board, "u1", {"routes": ["press"]}) is None


def test_release_multiple_sources_and_paired_search_languages():
    board = _board(
        requests=[
            {"ids": ["dur-tok", "web-tok"], "rights": {"event": "e1"}},
            {"ids": ["tok-ja", "tok-en"], "rights": {"event": "e2"}},
            {"ids": ["feed-tok", "ja-tok"], "rights": {"event": "e3"}},
        ],
        record_drafts={
            "rec-1": {"ids": ["dur-2", "hub-2", "en-tok"], "rights": {"event": "e4"}},
        },
        search_refs={
            "web-tok": ["ja", "en"],
            "tok-ja": ["ja"],
            "tok-en": ["en"],
            "ja-tok": ["ja"],
            "en-tok": ["en"],
        },
    )
    assert lookup(board, "e1", {"event": "e1", "routes": ["durability", "web_search"]}) == [
        "durability",
        "web_search.en",
        "web_search.ja",
    ]
    assert lookup(board, "e2", {"event": "e2", "routes": ["web_search"]}) == [
        "web_search.en",
        "web_search.ja",
    ]
    assert lookup(
        board,
        "e3",
        {"event": "e3", "routes": ["official_rss", "web_search"], "rule_id": "renewed"},
        rules={"renewed": {"feed": "rss-1"}},
    ) == [_feed("official_rss", "rss-1"), "web_search.ja"]
    assert lookup(
        board, "e4", {"event": "e4", "routes": ["durability", "hf_hub", "web_search"]}
    ) == ["durability", "hf_hub", "web_search.en"]


def test_legacy_replay_and_unverifiable_search_fail_closed():
    board = _board(
        requests=[
            {"ids": ["t1"], "rights": {"event": "e1"}},
            {"ids": ["t2"], "rights": {"event": "dup"}},
            {"ids": ["t3"], "rights": {"event": "dup"}},
            {"ids": ["t-empty"], "rights": {"event": "e-empty"}},
            {"ids": ["t-bad"], "rights": {"event": "e-bad"}},
            {"ids": ["t-miss"], "rights": {"event": "e-miss"}},
        ],
        search_refs={"t-empty": [], "t-bad": ["de"]},
    )
    assert lookup(board, "e1", {"replay_id": "rep-1", "routes": ["durability"]}) is None
    assert lookup(board, "e1", {"event": "other", "routes": ["durability"]}) is None
    assert lookup(board, "e1", {"routes": ["web_search"]}) is None
    assert lookup(board, "missing", {"routes": ["web_search"]}) is None
    assert lookup(board, "dup", {"routes": ["web_search"]}) is None
    assert lookup(board, "e-empty", {"routes": ["web_search"]}) is None
    assert lookup(board, "e-bad", {"routes": ["web_search"]}) is None
    assert lookup(board, "e-miss", {"routes": ["durability", "web_search"]}) is None
    assert lookup(_board(), "e1", {"routes": ["web_search"]}) is None
    assert lookup(board, "e1", {"bulletin": "gcp", "routes": ["durability"]}) is None
    assert lookup(board, "", None) is None
    assert lookup("bad", "e1", None) is None


def test_reached_aggregates_and_propagates_unknown():
    official = _feed("official_rss", "rule-1")
    report = _feed("report_rss", "rule-2")
    assert reached({}) == {}
    assert reached(
        {
            "e1": ["arxiv", "web_search.ja", "web_search.en"],
            "e2": ["arxiv", "arxiv"],
            "e3": ["cloud_notes", "bulletin.gcp"],
            "e4": [official, report, "durability", "hf_hub"],
        }
    ) == {
        "arxiv": 2,
        "bulletin.gcp": 1,
        "cloud_notes": 1,
        "durability": 1,
        "hf_hub": 1,
        official: 1,
        report: 1,
        "web_search.en": 1,
        "web_search.ja": 1,
    }
    assert reached({"e1": ["arxiv"], "e2": None}) is None
    assert reached({"e1": ["official_rss.not-hex"]}) is None
    assert reached({"e1": []}) is None
    assert reached({"e1": "arxiv"}) is None
    assert reached(None) is None
