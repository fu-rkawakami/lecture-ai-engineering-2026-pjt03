"""Unit tests for per-source discovery outcomes."""

from datetime import date, timedelta

import pytest

from pjt03.common.clock import millis
from pjt03.common.config import digest, encoded
from pjt03.daily import source_outcomes
from pjt03.daily.desk import minute
from pjt03.discovery import bulletins, cloud_notes
from pjt03.operations import bulletin_updates, cloud_updates, feed_rules

DAY = date(2026, 12, 25)
UNTIL_MS = millis(minute(date(2026, 12, 28), 0))
REGISTERED_AT = millis(minute(DAY - timedelta(days=1), 12))


def _plan(routes=("durability", "hf_hub", "web_search")):
    return {
        "routes": list(routes),
        "policy_id": "test-plan",
        "until": UNTIL_MS,
        "min_interval_s": 3600,
        "metadata": True,
        "search_bounds_verified": "web_search" in routes,
    }


def _binding(*, purpose="early", plan=None, feed_map=None, bulletin_map=None):
    plan = _plan() if plan is None else plan
    return {
        "purpose": purpose,
        "grant": "grant-1",
        "until": UNTIL_MS,
        "discovery_plan": plan,
        "feed_rules": feed_map or {},
        "bulletin_grants": bulletin_map or {},
    }


def _feed_rule(plan, **overrides):
    rule = {
        "feed": "https://example.org/news/rss.xml",
        "prefix": "https://example.org/news/",
        "issuer": "Raw Vendor Name",
        "product": "Widget",
        "hub_org": "",
        "interval": 3600,
        "basis": "https://example.org/terms",
        "draft_basis": "https://example.org/terms",
        "until": "2026-12-27",
        "reviewed": "2026-12-24",
        "registered_at": REGISTERED_AT,
        "grant": "grant-1",
        "plan": digest(encoded(plan)),
        "revision": 1,
    }
    rule.update(overrides)
    return feed_rules._key(rule), rule


def _bulletin_grant(binding, name):
    issuer, feed, prefix = bulletins.FEEDS[name]
    rule = {
        "name": name,
        "issuer": issuer,
        "feed": feed,
        "prefix": prefix,
        "basis": bulletin_updates.BASIS[name],
        "license": cloud_notes.LICENSE,
        "issued": REGISTERED_AT,
        "until": millis(minute(date(2026, 12, 28), 0)),
        "reviewed": "2026-12-24",
    }
    return {"key": bulletin_updates._key(binding, rule), "rule": rule}


def test_valid_ids_and_feed_id():
    oid = source_outcomes.feed_id("official_rss", "rule-alpha")
    rid = source_outcomes.feed_id("report_rss", "rule-beta")
    assert oid == "official_rss." + digest(b"rule-alpha")[:16]
    assert rid == "report_rss." + digest(b"rule-beta")[:16]
    assert source_outcomes.valid_ids(["arxiv", "web_search.ja", oid, rid]) == [
        "arxiv",
        "web_search.ja",
        oid,
        rid,
    ]
    for bad in (
        None,
        [],
        ("arxiv",),
        "arxiv",
        ["arxiv", "arxiv"],
        ["unknown"],
        ["web_search"],
        ["bulletin.other"],
        ["official_rss." + "A" * 16],
        ["official_rss." + "a" * 15],
        ["official_rss." + "a" * 16 + "\n"],
        [True],
    ):
        assert source_outcomes.valid_ids(bad) is None
    for route, key in (
        ("rss", "k"),
        ("arxiv", "k"),
        ("official_rss", ""),
        ("official_rss", None),
    ):
        with pytest.raises(ValueError):
            source_outcomes.feed_id(route, key)


def test_capture_arxiv_always_and_plan_routes():
    plan = _plan(routes=("durability",))
    binding = _binding(purpose="daily", plan=plan)
    run = {"sk": DAY.isoformat()}
    board = {
        "view": {
            "routes": [
                {"id": "arxiv", "status": "DONE", "count": 4},
                {"id": "durability", "status": "DONE", "count": 10, "dated_count": 3},
                {"id": "hf_hub", "status": "DONE", "count": 5},
            ]
        },
        "search_results": {"ja": {"status": "DONE", "count": 2, "reason": ""}},
    }
    source_outcomes.capture(run, board, binding)
    assert run["source_outcomes"] == {
        "arxiv": {"status": "DONE", "count": 4, "reason": None, "dated_count": None},
        "durability": {"status": "DONE", "count": 10, "reason": None, "dated_count": 3},
    }


def test_capture_search_results_and_missing_slots():
    plan = _plan(routes=("web_search",))
    binding = _binding(purpose="daily", plan=plan)
    run = {"sk": DAY.isoformat()}
    board = {
        "view": {"routes": []},
        "search_results": {
            "ja": {"status": "HELD", "count": None, "reason": "NO_SEARCH"},
            "fr": {"status": "DONE", "count": 9, "reason": ""},
        },
    }
    source_outcomes.capture(run, board, binding)
    assert run["source_outcomes"] == {
        "arxiv": {"status": "UNRECORDED", "count": None, "reason": None, "dated_count": None},
        "web_search.ja": {
            "status": "HELD",
            "count": None,
            "reason": "NO_SEARCH",
            "dated_count": None,
        },
        "web_search.en": {
            "status": "UNRECORDED",
            "count": None,
            "reason": None,
            "dated_count": None,
        },
    }


def test_capture_durability_rejects_bad_dated_count():
    plan = _plan(routes=("durability",))
    binding = _binding(purpose="daily", plan=plan)
    for bad_dated in (True, -1, 11, "2"):
        run = {"sk": DAY.isoformat()}
        board = {
            "view": {
                "routes": [
                    {"id": "arxiv", "status": "EMPTY", "count": 0},
                    {
                        "id": "durability",
                        "status": "DONE",
                        "count": 10,
                        "dated_count": bad_dated,
                    },
                ]
            }
        }
        source_outcomes.capture(run, board, binding)
        assert run["source_outcomes"]["durability"]["dated_count"] is None


def test_capture_early_cloud_bulletins_and_direct_feeds():
    plan = _plan(routes=("durability", "hf_hub"))
    cloud_key, cloud_rule = _feed_rule(plan, **cloud_updates.SCOPE)
    off_key, off_rule = _feed_rule(
        plan,
        feed="https://vendor.example/feed.xml",
        prefix="https://vendor.example/blog/",
        issuer="Secret Vendor",
        discover_from_feed=True,
    )

    def media(name):
        return _feed_rule(
            plan,
            feed=f"https://{name}.example/feed.xml",
            prefix=f"https://{name}.example/articles/",
            issuer="Secret Outlet",
            product="Gadget",
            discover_from_feed=True,
            source_kind="report",
            source_name="Example Media",
            report_headlines=True,
            outlet_reviewed=True,
        )

    rep_key, rep_rule = media("media")
    lim_key, lim_rule = media("limit")
    unrec_key, unrec_rule = media("missing")
    inactive_key, inactive_rule = _feed_rule(
        plan,
        feed="https://plain.example/feed.xml",
        prefix="https://plain.example/blog/",
        issuer="Plain",
    )
    binding = _binding(
        purpose="early",
        plan=plan,
        feed_map={
            cloud_key: cloud_rule,
            off_key: off_rule,
            rep_key: rep_rule,
            lim_key: lim_rule,
            unrec_key: unrec_rule,
            inactive_key: inactive_rule,
        },
    )
    binding["bulletin_grants"] = {
        "gcp": _bulletin_grant(binding, "gcp"),
        "workers": _bulletin_grant(binding, "workers"),
        "gateway": _bulletin_grant(binding, "gateway"),
    }
    run = {
        "sk": DAY.isoformat(),
        "cloud_obtained": 2,
        "bulletin_counts": {"gcp": 0, "workers": -1},
    }
    board = {
        "view": {
            "routes": [
                {"id": "arxiv", "status": "EMPTY", "count": 0},
                {"id": "durability", "status": "DONE", "count": 3, "dated_count": 1},
                {"id": "hf_hub", "status": "HELD", "count": None, "reason": "RATE_LIMITED"},
            ]
        },
        "feed_attempt": {"rule": off_key, "state": "DONE", "obtained": 0},
        "media_attempts": {
            rep_key: {"rule": rep_key, "state": "DONE", "obtained": 2},
            lim_key: {"rule": lim_key, "state": "AUTO_LIMIT"},
            unrec_key: {"rule": "wrong-rule", "state": "DONE", "obtained": 9},
        },
    }
    source_outcomes.capture(run, board, binding)
    out = run["source_outcomes"]
    assert out["cloud_notes"]["count"] == 2
    resumed = dict(run, cloud_failure=True)
    source_outcomes.capture(
        resumed, dict(board, papers_obtained=2, papers_failed="FETCH_REFUSED"), binding
    )
    assert resumed["source_outcomes"]["cloud_notes"]["count"] == 2
    assert resumed["source_outcomes"]["arxiv"]["status"] == "PARTIAL"
    stopped = dict(run, cloud_not_run=True, bulletin_not_run=["workers"])
    source_outcomes.capture(stopped, board, binding)
    for key in ("cloud_notes", "bulletin.workers"):
        entry = stopped["source_outcomes"][key]
        assert entry["status"] == "NOT_RUN" and entry["reason"] == "INTERVAL"
    assert out["bulletin.gcp"]["status"] == "EMPTY"
    assert out["bulletin.workers"]["status"] == "FAILED"
    assert out["bulletin.gateway"]["status"] == "UNRECORDED"
    assert out["hf_hub"]["reason"] == "UNCONFIRMED"
    off_id = source_outcomes.feed_id("official_rss", off_rule["feed"])
    rep_id = source_outcomes.feed_id("report_rss", rep_rule["feed"])
    lim_id = source_outcomes.feed_id("report_rss", lim_rule["feed"])
    unrec_id = source_outcomes.feed_id("report_rss", unrec_rule["feed"])
    assert out[off_id] == {"status": "EMPTY", "count": 0, "reason": None, "dated_count": 0}
    assert out[rep_id] == {"status": "DONE", "count": 2, "reason": None, "dated_count": 2}
    assert out[lim_id]["status"] == "NOT_RUN"
    assert out[lim_id]["reason"] == "AUTO_LIMIT"
    assert out[unrec_id]["status"] == "UNRECORDED"
    assert source_outcomes.feed_id("official_rss", inactive_rule["feed"]) not in out
    assert source_outcomes.feed_id("official_rss", cloud_rule["feed"]) not in out
    rendered = source_outcomes.display(run)
    names = {row["source_id"]: row["display_name"] for row in rendered}
    assert names["cloud_notes"] == "Google Cloud Gemini専用"
    assert "Secret" not in names[off_id]
    assert "Secret" not in names[rep_id]


def test_capture_cloud_failure_and_history_unavailable():
    plan = _plan(routes=())
    cloud_key, cloud_rule = _feed_rule(plan, **cloud_updates.SCOPE)
    off_key, off_rule = _feed_rule(
        plan,
        feed="https://vendor.example/hist.xml",
        prefix="https://vendor.example/blog/",
        discover_from_feed=True,
    )
    binding = _binding(
        purpose="early", plan=plan, feed_map={cloud_key: cloud_rule, off_key: off_rule}
    )
    run = {"sk": DAY.isoformat(), "cloud_matched": 3, "cloud_failure": True}
    board = {
        "view": {"routes": [{"id": "arxiv", "status": "EMPTY", "count": 0}]},
        "feed_attempt": {"rule": off_key, "state": "HISTORY_UNAVAILABLE"},
    }
    source_outcomes.capture(run, board, binding)
    off_id = source_outcomes.feed_id("official_rss", off_rule["feed"])
    assert run["source_outcomes"]["cloud_notes"]["status"] == "FAILED"
    assert run["source_outcomes"]["cloud_notes"]["count"] is None
    assert run["source_outcomes"][off_id] == {
        "status": "NOT_RUN",
        "count": None,
        "reason": "HISTORY_UNAVAILABLE",
        "dated_count": None,
    }


def test_display_handles_absent_empty_and_sanitization():
    assert source_outcomes.display({}) is None
    assert source_outcomes.display({"source_outcomes": None}) is None
    assert source_outcomes.display({"source_outcomes": "bad"}) is None
    assert source_outcomes.display({"source_outcomes": {}}) == []
    assert source_outcomes.display({"source_outcomes": {"unknown": {}}}) is None

    oid = source_outcomes.feed_id("official_rss", "k1")
    run = {
        "source_outcomes": {
            "official_rss.raw-issuer": {"status": "DONE", "count": 1},
            "bad": {"status": "DONE", "count": 1},
            "arxiv": {"status": "DONE", "count": 2, "reason": "FREE TEXT"},
            "durability": {"status": "DONE", "count": 5, "dated_count": True},
            "hf_hub": {"status": "HELD", "count": 9, "reason": "RAW_ERROR"},
            "web_search.ja": {"status": "EMPTY", "count": 1, "reason": "NO_SEARCH"},
            "web_search.en": {"status": "DONE", "count": 0, "reason": "OUTCOME_UNKNOWN"},
            "cloud_notes": {"status": "NOT_RUN", "count": 3, "reason": "AUTO_LIMIT"},
            "bulletin.gcp": {"status": "UNRECORDED", "count": 2, "reason": "OUTCOME_UNKNOWN"},
            "bulletin.workers": {"status": "BAD", "count": 2, "reason": "INTERVAL"},
            oid: {"status": "EMPTY", "count": 0, "reason": "BAD"},
        },
        "source_reached": {
            "arxiv": 1,
            "durability": True,
            "hf_hub": -1,
            "cloud_notes": 4,
            "bulletin.gcp": 2,
        },
    }
    rows = {row["source_id"]: row for row in source_outcomes.display(run)}
    assert set(rows) == {
        "arxiv",
        "durability",
        "hf_hub",
        "web_search.ja",
        "web_search.en",
        "cloud_notes",
        "bulletin.gcp",
        "bulletin.workers",
        oid,
    }
    assert rows["arxiv"] == {
        "source_id": "arxiv",
        "display_name": "arXiv",
        "status": "DONE",
        "count": 2,
        "unit": "PAPER",
        "reached": 1,
        "dated_count": None,
        "reason_code": None,
    }
    assert rows["durability"]["dated_count"] is None
    assert rows["durability"]["reached"] is None
    assert rows["hf_hub"]["count"] is None
    assert rows["hf_hub"]["reason_code"] is None
    assert rows["hf_hub"]["reached"] is None
    assert rows["web_search.ja"]["status"] == "UNRECORDED"
    assert rows["web_search.ja"]["count"] is None
    assert rows["web_search.ja"]["reason_code"] is None
    assert rows["web_search.ja"]["reached"] is None
    assert rows["web_search.en"]["status"] == "UNRECORDED"
    assert rows["web_search.en"]["reason_code"] is None
    assert rows["cloud_notes"]["count"] is None
    assert rows["cloud_notes"]["reason_code"] == "AUTO_LIMIT"
    assert rows["cloud_notes"]["reached"] is None
    assert rows["bulletin.gcp"]["count"] is None
    assert rows["bulletin.gcp"]["reason_code"] == "OUTCOME_UNKNOWN"
    assert rows["bulletin.gcp"]["reached"] is None
    assert rows["bulletin.workers"]["status"] == "UNRECORDED"
    assert rows["bulletin.workers"]["reason_code"] is None
    assert rows[oid]["reached"] == 0
    assert rows[oid]["reason_code"] is None

    no_reached = {"source_outcomes": {"arxiv": {"status": "DONE", "count": 1}}}
    assert source_outcomes.display(no_reached)[0]["reached"] is None

    valid_dated = {
        "source_outcomes": {
            "durability": {"status": "DONE", "count": 4, "dated_count": 2},
            "hf_hub": {"status": "PARTIAL", "count": 2, "reason": "CALL_INCOMPLETE"},
        },
        "source_reached": {"durability": 1},
    }
    parsed = {r["source_id"]: r for r in source_outcomes.display(valid_dated)}
    assert parsed["durability"]["dated_count"] == 2
    assert parsed["durability"]["reached"] == 1
    assert parsed["hf_hub"]["status"] == "PARTIAL"
    assert parsed["hf_hub"]["count"] == 2
    assert parsed["hf_hub"]["reason_code"] == "CALL_INCOMPLETE"
    assert parsed["hf_hub"]["reached"] == 0


@pytest.mark.parametrize("count,status", [(0, "FAILED"), (2, "PARTIAL")])
def test_paper_failure_is_not_an_empty_feed(count, status):
    row = source_outcomes.papers(count, "TEMPORARY_FAILURE")
    assert row["status"] == status and row["count"] == (count or None)
    assert source_outcomes.papers(0)["status"] == "EMPTY"
    assert source_outcomes.papers(3)["status"] == "DONE"
    assert source_outcomes.papers(0, "untrusted detail")["reason"] is None
