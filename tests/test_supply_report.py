"""Offline tests for #37 supply-diversity and initial-supply report."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from pjt03.daily import pipeline
from pjt03.daily.supply_report import (
    SupplyReportError,
    _aggregate_measured_diversity,
    build_report,
    render_markdown,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import report_supply_diversity as cli


def _stages(passed: int, **extra: int) -> dict[str, int]:
    data = dict.fromkeys(pipeline.FIELDS, 0)
    data["passed"] = passed
    data.update(extra)
    return data


def _night(
    papers: int,
    products: int,
    assisted: int = 0,
    *,
    mode: str = "daily",
    run_id: str = "grant-canary-secret-1",
    state: str = "DONE",
    include_initial: bool = True,
    record_counts=...,
    overlap_held=None,
) -> dict:
    row: dict = dict(
        mode=mode,
        run_id=run_id,
        state=state,
        pipeline=_stages(papers + products + assisted),
    )
    if include_initial:
        row["initial_supply"] = dict(papers=papers, products=products, assisted=assisted)
    if record_counts is not ...:
        row["record_counts"] = record_counts
    if overlap_held is not None:
        row["bulletin_overlap_held"] = overlap_held
    return row


def _paper(
    eid: str,
    day: str,
    url: str,
    *,
    run_id: str = "grant-canary-secret-1",
    routes=None,
    state: str = "READY",
    primary: int = 2,
    topic: str = "K02",
    body_canary: str = "SECRET_BODY_TEXT_DO_NOT_LEAK",
) -> dict:
    return dict(
        sk=eid,
        run_id=run_id,
        due=day,
        state=state,
        night_pass=dict(day=day, origin="papers", repaired=False),
        item=dict(
            url=url, source="arXiv", primary=primary, related=[], topic=topic, title=body_canary
        ),
        discovery_source_ids=routes if routes is not None else ["arxiv"],
    )


def _product(
    eid: str,
    day: str,
    url: str,
    issuer: str,
    *,
    run_id: str = "grant-canary-secret-1",
    rights: dict | None = None,
    routes=None,
    state: str = "APPROVED",
    origin: str = "products",
    primary: int = 7,
    topic: str = "K07",
    night_day: str | None = None,
    body_canary: str = "SECRET_PRODUCT_BODY_DO_NOT_LEAK",
) -> dict:
    return dict(
        sk=eid,
        run_id=run_id,
        due=day,
        state=state,
        night_pass=dict(day=night_day or day, origin=origin, repaired=False),
        release=dict(rights=rights if rights is not None else dict(source_kind="official")),
        item=dict(
            url=url,
            source=issuer,
            primary=primary,
            related=[],
            topic=topic,
            title=body_canary,
        ),
        discovery_source_ids=routes if routes is not None else ["official_rss." + "a" * 16],
    )


def _matching_news(
    days: list[str], counts: list[tuple[int, int]], *, run_id: str = "grant-canary-secret-1"
) -> list[dict]:
    rows: list[dict] = []
    for i, (d, (papers, products)) in enumerate(zip(days, counts, strict=True)):
        for p in range(papers):
            rows.append(
                _paper(
                    f"p-{i}-{p}", d, f"https://arxiv.org/abs/2612.{i:02d}{p:03d}v1", run_id=run_id
                )
            )
        for r in range(products):
            rows.append(
                _product(
                    f"r-{i}-{r}",
                    d,
                    f"https://openai.com/index/d-{i}-{r}/",
                    "OpenAI",
                    run_id=run_id,
                )
            )
    return rows


def _seven_day_fixture() -> dict:
    days = [f"2026-12-{d:02d}" for d in range(18, 25)]
    nights = {
        days[0]: _night(1, 2, record_counts={"pinned": 1}),
        days[1]: _night(0, 2, overlap_held=1),
        days[2]: _night(1, 2, state="PARTIAL"),
        days[3]: _night(0, 1, assisted=1),
        days[4]: _night(0, 0, record_counts={}),
        days[5]: _night(0, 2),
        days[6]: _night(1, 2),
    }
    news = [
        # Day 1: paper + same product seen via two routes (not double counted)
        _paper("e1-paper", days[0], "https://arxiv.org/abs/2612.00001v1", state="PUBLISHED"),
        _product(
            "e1-prod-a",
            days[0],
            "https://openai.com/index/example-release-1/",
            "OpenAI",
            routes=["official_rss." + "a" * 16, "web_search.ja"],
        ),
        _product(
            "e1-prod-a-dup",
            days[0],
            "https://openai.com/index/example-release-1",
            "OpenAI",
            routes=["web_search.en"],
        ),
        # Day 2: #26 GCP exact availability key + ambiguous GCP (availability[1] is None)
        _product(
            "e2-gcp-1",
            days[1],
            "https://docs.cloud.google.com/release-notes#dec-19",
            "Google Cloud",
            rights=dict(bulletin="gcp", availability=["group-a", "hash-1"], sections=["A", "B"]),
            routes=["bulletin.gcp"],
        ),
        _product(
            "e2-gcp-ambig",
            days[1],
            "https://docs.cloud.google.com/release-notes#dec-19-ambig",
            "Google Cloud",
            rights=dict(bulletin="gcp", availability=["group-b", None]),
            routes=["bulletin.gcp"],
        ),
        # Day 3: resumed run (counted once as initial automatic)
        _paper("e3-paper", days[2], "https://arxiv.org/abs/2612.00003v1"),
        _product(
            "e3-prod-1",
            days[2],
            "https://www.anthropic.com/news/sample-model",
            "Anthropic",
            routes=["official_rss." + "b" * 16],
        ),
        _product(
            "e3-prod-2",
            days[2],
            "https://openai.com/index/example-release-3/",
            "OpenAI",
            routes=["official_rss." + "a" * 16],
        ),
        # Day 4: 1 auto product + 1 assisted + 1 refill without night_pass
        _product(
            "e4-prod-1",
            days[3],
            "https://www.anthropic.com/news/sample-tool",
            "Anthropic",
            routes=["official_rss." + "b" * 16],
        ),
        _product(
            "e4-assisted",
            days[3],
            "https://openai.com/index/manual-backfill/",
            "OpenAI",
            origin="assisted",
            routes=["official_rss." + "a" * 16],
        ),
        dict(
            sk="e4-refill",
            run_id="grant-canary-secret-1",
            due=days[3],
            state="READY",
            release=dict(rights=dict(source_kind="official")),
            item=dict(
                url="https://openai.com/index/refill/", source="OpenAI", primary=1, topic="K01"
            ),
        ),
        # Day 6: record_grant (unknown issuer & unidentified list URL) + known issuer
        _product(
            "e6-record",
            days[5],
            "https://durabilitycurve.com/chart/",
            "Durability Credit",
            rights=dict(record_grant="rg-secret-1", source_kind="release_record"),
            routes=["durability"],
        ),
        _product(
            "e6-known",
            days[5],
            "https://openai.com/index/example-release-6/",
            "OpenAI",
            routes=["official_rss." + "a" * 16],
        ),
        # Day 7: normal arrivals
        _paper("e7-paper", days[6], "https://arxiv.org/abs/2612.00007v1"),
        _product(
            "e7-prod-1",
            days[6],
            "https://www.anthropic.com/news/sample-update-7",
            "Anthropic",
            routes=["official_rss." + "b" * 16],
        ),
        _product(
            "e7-prod-2",
            days[6],
            "https://openai.com/index/example-release-7/",
            "OpenAI",
            routes=["official_rss." + "a" * 16],
        ),
    ]
    issues = {
        days[0]: dict(ids=["e1-paper", "e1-prod-a"]),
        days[4]: dict(ids=[]),
        days[6]: dict(ids=["e7-paper", "e7-prod-1", "e7-prod-2"]),
    }
    bulletins = {days[1]: dict(overlap_count=1)}
    reviews = [dict(day=days[0], state="HELD", reason="EVIDENCE_REQUIRED")]
    return dict(
        start_day=days[0],
        end_day=days[-1],
        nights=nights,
        news=news,
        news_complete=True,
        issues=issues,
        bulletins=bulletins,
        reviews=reviews,
        pending_snapshot_verified=True,
        pending_snapshot_day=days[3],
    )


def test_seven_day_table_dedup_and_sanitization():
    payload = _seven_day_fixture()
    report = build_report(payload)
    assert report["mode"] == "daily"
    assert report["mixed_runs"] is False
    assert report["supply_scope"] == "complete"
    assert report["measured_days"] == 7
    assert report["missing_days"] == 0
    assert report["unrun_days"] == 0
    assert report["unmeasured_days"] == 0
    assert report["zero_days"] == 1
    assert report["automatic_papers"] == 3
    assert report["automatic_products"] == 11
    assert report["automatic_total"] == 14
    assert report["assisted_total"] == 1
    assert report["daily_target_met"] is False
    assert report["early_week_met"] is None

    div = report["diversity"]
    assert div["scope"] == "complete"
    assert div["unique_identified_total"] == 11
    assert div["unidentified_identity_count"] == 2  # e2-gcp-ambig, e6-record
    assert div["total_unique_all"] == 13
    assert div["ambiguous_overlap_held_total"] == 1
    assert div["by_issuer"] == {
        "Anthropic": 3,
        "Google Cloud": 1,
        "OpenAI": 4,
        "arXiv": 3,
    }
    assert div["top_issuer"] == "OpenAI"
    assert div["top_issuer_count"] == 4
    assert div["identified_known_issuer_total"] == 11
    assert div["top_issuer_share"] == pytest.approx(4 / 11)
    assert div["other_issuers_count"] == 7
    assert div["selection_by_issuer"] is None
    assert div["by_route"]["official_rss"] == 7
    assert div["by_route"]["web_search.ja"] == 1
    assert div["by_route"]["web_search.en"] == 1

    # Pending carryover is ONLY reported on the verified snapshot day, never retroactively.
    days = {r["day"]: r for r in report["days"]}
    assert days["2026-12-18"]["record_counts"] == {"pinned": 1}
    assert days["2026-12-18"]["low_publication"] is True
    assert days["2026-12-22"]["record_counts"] == {}
    assert days["2026-12-22"]["day_status"] == "zero"
    assert days["2026-12-23"]["record_counts"] is None
    assert days["2026-12-24"]["low_publication"] is False
    assert days["2026-12-21"]["manual_or_followup"] == 2
    assert days["2026-12-21"]["carryover_pending"] == 1
    assert days["2026-12-20"]["carryover_pending"] is None
    assert days["2026-12-24"]["carryover_pending"] is None
    assert days["2026-12-18"]["hold_reasons"] == {"EVIDENCE_REQUIRED": 1}

    rendered_json = json.dumps(report, ensure_ascii=False)
    rendered_md = render_markdown(report)
    for canary in (
        "SECRET_BODY_TEXT_DO_NOT_LEAK",
        "SECRET_PRODUCT_BODY_DO_NOT_LEAK",
        "grant-canary-secret-1",
        "rg-secret-1",
        "e1-prod-a",
        "https://openai.com",
        "a" * 16,
    ):
        assert canary not in rendered_json
        assert canary not in rendered_md


def test_adding_duplicate_route_does_not_inflate_unique_total():
    base = _seven_day_fixture()
    r1 = build_report(base)
    expanded = _seven_day_fixture()
    expanded["nights"][base["start_day"]]["initial_supply"]["products"] += 1
    expanded["nights"][base["start_day"]]["pipeline"]["passed"] += 1
    expanded["news"].append(
        _product(
            "e1-prod-a-route3",
            "2026-12-18",
            "https://openai.com/index/example-release-1/",
            "OpenAI",
            routes=["report_rss." + "c" * 16],
        )
    )
    r2 = build_report(expanded)
    assert r2["diversity"]["unique_identified_total"] == r1["diversity"]["unique_identified_total"]
    assert r2["diversity"]["by_issuer"] == r1["diversity"]["by_issuer"]
    assert r2["diversity"]["by_route"]["report_rss"] == 1


def test_daily_reconstruction_and_saved_precedence():
    days = [f"2026-12-{d:02d}" for d in range(18, 25)]
    nights = {d: _night(1, 2, include_initial=False) for d in days}
    nights[days[0]] = _night(1, 2, assisted=1, include_initial=False)
    news = _matching_news(days, [(1, 2)] * 7)
    news.append(
        _product(
            "r-0-assisted",
            days[0],
            "https://openai.com/index/assisted-0/",
            "OpenAI",
            origin="assisted",
        )
    )
    payload = dict(
        start_day=days[0], end_day=days[-1], nights=nights, news=news, news_complete=True
    )
    report = build_report(payload)
    assert report["reconstructed_days"] == 7
    assert report["saved_days"] == 0
    assert report["automatic_total"] == 21
    assert report["automatic_products"] == 14
    assert report["assisted_total"] == 1
    assert report["daily_target_met"] is True
    assert report["early_week_met"] is None

    # Explicit damaged initial_supply must NOT be overwritten by reconstruction.
    damaged = dict(payload, nights={**nights, days[0]: _night(1, 2, include_initial=True)})
    damaged["nights"][days[0]]["initial_supply"]["papers"] = -1
    bad_saved = build_report(damaged)
    assert bad_saved["days"][0]["day_status"] == "unmeasured"
    assert bad_saved["days"][0]["supply_source"] == "saved_invalid"
    assert bad_saved["daily_target_met"] is None
    assert bad_saved["diversity"]["by_issuer"] is None

    # Missing origin or passed mismatch prevents reconstruction.
    bad_origin = json.loads(json.dumps(payload))
    bad_origin["news"][0]["night_pass"].pop("origin")
    r_origin = build_report(bad_origin)
    assert r_origin["days"][0]["day_status"] == "unmeasured"
    assert r_origin["daily_target_met"] is None

    bad_passed = json.loads(json.dumps(payload))
    bad_passed["nights"][days[1]]["pipeline"]["passed"] += 1
    r_passed = build_report(bad_passed)
    assert r_passed["days"][1]["day_status"] == "unmeasured"
    assert r_passed["daily_target_met"] is None

    # Duplicate ID invalidates completeness, reconstruction, and diversity dicts.
    dup = json.loads(json.dumps(payload))
    dup["news"].append(dict(dup["news"][0]))
    r_dup = build_report(dup)
    assert r_dup["news_complete"] is False
    assert r_dup["daily_target_met"] is None
    assert r_dup["diversity"]["scope"] == "none"
    assert r_dup["diversity"]["unique_identified_total"] is None
    assert r_dup["diversity"]["by_issuer"] is None

    # early mode must NOT reconstruct missing initial_supply when passed > 0.
    early_missing = dict(
        start_day=days[0],
        end_day=days[-1],
        nights={d: _night(2, 3, mode="early", include_initial=False) for d in days},
        news=_matching_news(days, [(2, 3)] * 7),
        news_complete=True,
    )
    r_early = build_report(early_missing)
    assert r_early["days"][0]["day_status"] == "unmeasured"
    assert r_early["early_week_met"] is None


def test_saved_supply_contradiction_with_complete_news():
    days = [f"2026-12-{d:02d}" for d in range(18, 25)]
    nights = {d: _night(1, 2, mode="daily") for d in days}
    # news=[] with news_complete=True contradicts saved 21/14 counts.
    res = build_report(
        dict(start_day=days[0], end_day=days[-1], nights=nights, news=[], news_complete=True)
    )
    assert res["daily_target_met"] is None
    assert res["supply_scope"] == "none"
    assert res["automatic_total"] is None
    assert res["days"][0]["supply_consistent"] is False
    assert res["days"][0]["supply_source"] == "saved_inconsistent"
    assert res["days"][0]["saved_initial_supply"] == dict(papers=1, products=2, assisted=0)
    assert res["diversity"]["by_issuer"] is None
    assert res["diversity"]["total_unique_all"] is None


def test_target_boundaries_mixed_runs_and_missing_vs_unrun():
    days = [f"2026-12-{d:02d}" for d in range(18, 25)]

    def make_daily(counts):
        return build_report(
            dict(
                start_day=days[0],
                end_day=days[-1],
                nights={
                    d: _night(p, r, mode="daily") for d, (p, r) in zip(days, counts, strict=True)
                },
                news=_matching_news(days, counts),
                news_complete=True,
            )
        )

    assert make_daily([(1, 2)] * 7)["daily_target_met"] is True
    assert make_daily([(1, 2)] * 6 + [(0, 2)])["daily_target_met"] is False  # 20 / 14
    assert make_daily([(1, 2)] * 6 + [(2, 1)])["daily_target_met"] is False  # 21 / 13

    def make_early(counts):
        return build_report(
            dict(
                start_day=days[0],
                end_day=days[-1],
                nights={
                    d: _night(p, r, mode="early") for d, (p, r) in zip(days, counts, strict=True)
                },
                news=_matching_news(days, counts),
                news_complete=True,
            )
        )

    ok_early = make_early([(2, 3)] * 6 + [(0, 0)])
    assert ok_early["early_week_met"] is True
    assert ok_early["daily_target_met"] is None
    ng_early = make_early([(2, 3)] * 5 + [(3, 2), (0, 0)])
    assert ng_early["early_week_met"] is False

    # Distinguish missing day, explicit unrun state, and unknown/bogus state.
    nights = {d: _night(1, 2, mode="daily") for d in days}
    news = _matching_news(days, [(1, 2)] * 7)
    combo = dict(nights)
    combo.pop(days[1])  # missing
    combo[days[2]] = _night(1, 2, state="FAILED")  # explicit unrun
    combo[days[3]] = _night(1, 2, state="BOGUS_STATE")  # unknown -> unmeasured
    r_combo = build_report(
        dict(start_day=days[0], end_day=days[-1], nights=combo, news=news, news_complete=True)
    )
    assert r_combo["missing_days"] == 1
    assert r_combo["unrun_days"] == 1
    assert r_combo["unmeasured_days"] == 1
    assert r_combo["daily_target_met"] is None
    by_day = {r["day"]: r["day_status"] for r in r_combo["days"]}
    assert by_day[days[1]] == "missing"
    assert by_day[days[2]] == "unrun"
    assert by_day[days[3]] == "unmeasured"
    # Diversity counts ONLY measured days (4 days * 3 = 12), never the 3 unmeasured days.
    assert r_combo["automatic_total"] == 12
    assert r_combo["diversity"]["scope"] == "partial"
    assert r_combo["diversity"]["unique_identified_total"] == 12
    assert r_combo["diversity"]["total_unique_all"] == 12

    # All days unknown state with valid mode/run_id and news=[] -> diversity is None, not 0 / {}.
    all_unknown_state = build_report(
        dict(
            start_day=days[0],
            end_day=days[-1],
            nights={d: _night(0, 0, state="UNKNOWN_STATE") for d in days},
            news=[],
            news_complete=True,
        )
    )
    assert all_unknown_state["measured_days"] == 0
    assert all_unknown_state["automatic_total"] is None
    assert all_unknown_state["diversity"]["scope"] == "none"
    assert all_unknown_state["diversity"]["unique_identified_total"] is None
    assert all_unknown_state["diversity"]["by_issuer"] is None
    assert all_unknown_state["diversity"]["by_medium"] is None
    assert all_unknown_state["diversity"]["by_route"] is None

    # Incomplete news or mixed runs -> diversity outputs are None, never 0 / {}.
    r_inc = build_report(
        dict(start_day=days[0], end_day=days[-1], nights=nights, news=[], news_complete=False)
    )
    assert r_inc["daily_target_met"] is None
    assert r_inc["diversity"]["scope"] == "none"
    assert r_inc["diversity"]["by_issuer"] is None
    assert r_inc["diversity"]["total_unique_all"] is None
    assert r_inc["lectures"] is None
    assert r_inc["topics"] is None

    mixed_mode = dict(nights)
    mixed_mode[days[0]] = _night(1, 2, mode="early")
    r_mix = build_report(
        dict(start_day=days[0], end_day=days[-1], nights=mixed_mode, news=news, news_complete=True)
    )
    assert r_mix["mixed_runs"] is True
    assert r_mix["supply_scope"] == "none"
    assert r_mix["automatic_total"] is None
    assert r_mix["diversity"]["by_issuer"] is None
    assert r_mix["daily_target_met"] is None
    assert r_mix["early_week_met"] is None

    # All days unmeasured -> automatic totals are None, not 0.
    all_missing = build_report(
        dict(start_day=days[0], end_day=days[-1], nights={}, news=[], news_complete=True)
    )
    assert all_missing["supply_scope"] == "none"
    assert all_missing["automatic_total"] is None
    assert all_missing["automatic_papers"] is None
    assert all_missing["automatic_products"] is None
    assert all_missing["five_with_three_days"] is None
    assert all_missing["missing_days"] == 7


def test_media_outlet_not_issuer_and_order_independent_conflict():
    days = ["2026-12-18", "2026-12-19"]
    # Media report with item.source="CodeZine" must NOT become issuer="CodeZine".
    report_media = build_report(
        dict(
            start_day=days[0],
            end_day=days[1],
            nights={days[0]: _night(0, 2), days[1]: _night(0, 0)},
            news=[
                _product(
                    "m1",
                    days[0],
                    "https://codezine.jp/article/detail/99999",
                    "CodeZine",
                    rights=dict(press="codezine", source_kind="report"),
                    routes=["report_rss." + "d" * 16],
                ),
                _product(
                    "m2",
                    days[0],
                    "https://publickey1.jp/blog/26/example.html",
                    "Publickey",
                    rights=dict(press="publickey", source_kind="report", issuer="OpenAI"),
                    routes=["report_rss." + "e" * 16],
                ),
            ],
            news_complete=True,
        )
    )
    assert report_media["diversity"]["unidentified_identity_count"] == 0
    assert report_media["diversity"]["by_issuer"] == {"OpenAI": 1, "unknown": 1}
    assert report_media["diversity"]["by_medium"] == {"report": 2}
    assert "CodeZine" not in report_media["diversity"]["by_issuer"]
    assert "Publickey" not in report_media["diversity"]["by_issuer"]
    assert report_media["diversity"]["total_unique_all"] == 2

    # Conflicting issuers on the same announcement must yield "unknown" regardless of input order.
    r_a = _product(
        "c1",
        days[0],
        "https://example.org/shared-announcement",
        "OpenAI",
        rights=dict(
            source_kind="official",
            issuer="OpenAI",
            product="Shared",
            release="1.0",
            source_date=days[0],
            change="GA",
        ),
    )
    r_b = _product(
        "c2",
        days[0],
        "https://example.org/shared-announcement",
        "Anthropic",
        rights=dict(
            source_kind="official",
            issuer="Anthropic",
            product="Shared",
            release="1.0",
            source_date=days[0],
            change="GA",
        ),
    )
    nights = {days[0]: _night(0, 2), days[1]: _night(0, 0)}
    fwd = build_report(
        dict(start_day=days[0], end_day=days[1], nights=nights, news=[r_a, r_b], news_complete=True)
    )
    rev = build_report(
        dict(start_day=days[0], end_day=days[1], nights=nights, news=[r_b, r_a], news_complete=True)
    )
    assert fwd == rev
    assert fwd["diversity"]["by_issuer"] == {"unknown": 1}
    assert fwd["diversity"]["top_issuer_share"] is None


def test_zero_denominator_and_single_medium_reduction_comparison():
    days = ["2026-12-18", "2026-12-19"]
    zero_res = build_report(
        dict(
            start_day=days[0],
            end_day=days[1],
            nights={d: _night(0, 0) for d in days},
            news=[],
            news_complete=True,
        )
    )
    assert zero_res["diversity"]["top_issuer_share"] is None
    assert zero_res["diversity"]["top_issuer"] is None

    before = build_report(
        dict(
            start_day=days[0],
            end_day=days[1],
            nights={days[0]: _night(0, 4), days[1]: _night(0, 0)},
            news=[
                _product(f"o{i}", days[0], f"https://openai.com/index/a-{i}/", "OpenAI")
                for i in range(3)
            ]
            + [_product("a1", days[0], "https://www.anthropic.com/news/a1", "Anthropic")],
            news_complete=True,
        )
    )
    cut = build_report(
        dict(
            start_day=days[0],
            end_day=days[1],
            nights={days[0]: _night(0, 2), days[1]: _night(0, 0)},
            news=[
                _product("o1", days[0], "https://openai.com/index/a-1/", "OpenAI"),
                _product("a1", days[0], "https://www.anthropic.com/news/a1", "Anthropic"),
            ],
            news_complete=True,
        )
    )
    assert cut["diversity"]["top_issuer_share"] < before["diversity"]["top_issuer_share"]
    assert cut["diversity"]["total_unique_all"] < before["diversity"]["total_unique_all"]


def test_selection_candidates_and_cli_sanitized_errors(tmp_path, capsys):
    days = ["2026-12-18", "2026-12-19"]
    payload = dict(
        start_day=days[0],
        end_day=days[1],
        nights={d: _night(0, 0) for d in days},
        news=[],
        news_complete=True,
        selection_candidates_complete=True,
        selection_candidates={
            days[0]: [
                dict(url="https://openai.com/index/c1/"),
                dict(record_grant="secret-rg", issuer="SecretLab"),
                dict(press="codezine", source_kind="report", issuer="CodeZine"),
                dict(press=[]),
                dict(press={}),
            ],
            days[1]: [dict(route="arxiv")],
        },
    )
    res = build_report(payload)
    assert res["diversity"]["selection_by_issuer"] == {"OpenAI": 1, "arXiv": 1, "unknown": 4}
    assert "SecretLab" not in json.dumps(res)
    assert "CodeZine" not in json.dumps(res)

    # Non-string press (list/dict) must not raise TypeError or classify as official.
    non_str_press = build_report(
        dict(
            start_day=days[0],
            end_day=days[1],
            nights={days[0]: _night(0, 2), days[1]: _night(0, 0)},
            news=[
                _product(
                    "nsp-1",
                    days[0],
                    "https://example.org/non-str-1",
                    "Unknown",
                    rights=dict(press=[]),
                ),
                _product(
                    "nsp-2",
                    days[0],
                    "https://example.org/non-str-2",
                    "Unknown",
                    rights=dict(press={}),
                ),
            ],
            news_complete=True,
        )
    )
    assert non_str_press["diversity"]["by_medium"] == {"unknown": 2}
    assert non_str_press["diversity"]["by_issuer"] == {"unknown": 2}

    src = tmp_path / "canary_input.json"
    original_text = json.dumps(payload)
    src.write_text(original_text, encoding="utf-8")
    assert cli.main(["--input", str(src), "--format", "markdown"]) == 0
    out = capsys.readouterr().out
    assert "# 供給・発表元集計レポート" in out
    assert "・ニュース " in out
    assert "通常7日目標（合計21・ニュース14）" in out
    assert "本人用改善目標（5件以上・ニュース3件以上が6日以上）" in out
    assert "| 論文 | ニュース |" in out
    assert "・製品 " not in out
    assert "製品14" not in out
    assert "製品3件以上" not in out
    assert "| 製品 |" not in out
    assert "secret-rg" not in out

    # Same file (direct and via symlink) must be rejected without modifying input.
    assert cli.main(["--input", str(src), "--output", str(src)]) == 1
    assert capsys.readouterr().err == "ERROR:SAME_INPUT_OUTPUT\n"
    assert src.read_text(encoding="utf-8") == original_text

    link = tmp_path / "input_link.json"
    link.symlink_to(src)
    assert cli.main(["--input", str(src), "--output", str(link)]) == 1
    assert capsys.readouterr().err == "ERROR:SAME_INPUT_OUTPUT\n"
    assert src.read_text(encoding="utf-8") == original_text

    missing_path = tmp_path / "DO_NOT_LEAK_PATH.json"
    assert cli.main(["--input", str(missing_path)]) == 1
    err = capsys.readouterr().err
    assert err == "ERROR:FILE_ERROR\n"
    assert "DO_NOT_LEAK_PATH" not in err

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{SECRET_RAW_JSON", encoding="utf-8")
    assert cli.main(["--input", str(bad_json)]) == 1
    err = capsys.readouterr().err
    assert err == "ERROR:INVALID_JSON\n"
    assert "SECRET_RAW_JSON" not in err

    with pytest.raises(SupplyReportError) as exc:
        build_report(
            dict(
                start_day="CANARY_DATE",
                end_day="2026-12-19",
                nights={},
                news=[],
                news_complete=True,
            )
        )
    assert str(exc.value) == "INVALID_DATE_RANGE"
    assert "CANARY_DATE" not in str(exc.value)


def test_cli_formats_key_order_trailing_newlines_and_input_errors(tmp_path, capsys):
    payload = _seven_day_fixture()
    src = tmp_path / "seven.json"
    src.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    expected_report = build_report(payload)
    expected_json = json.dumps(expected_report, ensure_ascii=False, indent=2) + "\n"
    expected_md = render_markdown(expected_report)
    expected_both = expected_json + "\n" + expected_md

    assert cli.main(["--input", str(src), "--format", "json"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out == expected_json
    assert list(json.loads(captured.out)) == list(expected_report)

    assert cli.main(["--input", str(src), "--format", "markdown"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out == expected_md

    assert cli.main(["--input", str(src), "--format", "both"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out == expected_both

    # INVALID_INPUT and INVALID_DATE_RANGE via CLI keep sanitized fixed codes.
    bad_input = tmp_path / "bad_input.json"
    bad_input.write_text(json.dumps([]), encoding="utf-8")
    assert cli.main(["--input", str(bad_input)]) == 1
    assert capsys.readouterr().err == "ERROR:INVALID_INPUT\n"

    bad_date = tmp_path / "bad_date.json"
    bad_date.write_text(
        json.dumps(
            dict(
                start_day="CANARY_DATE",
                end_day="2026-12-19",
                nights={},
                news=[],
                news_complete=True,
            )
        ),
        encoding="utf-8",
    )
    assert cli.main(["--input", str(bad_date)]) == 1
    err = capsys.readouterr().err
    assert err == "ERROR:INVALID_DATE_RANGE\n"
    assert "CANARY_DATE" not in err


def test_tied_top_issuer_and_all_unknown_zero_denominator():
    days = ["2026-12-18", "2026-12-19"]
    nights = {days[0]: _night(0, 4), days[1]: _night(0, 0)}
    fwd_news = [
        _product("o1", days[0], "https://openai.com/index/t1/", "OpenAI"),
        _product("a1", days[0], "https://www.anthropic.com/news/t1", "Anthropic"),
        _product("o2", days[0], "https://openai.com/index/t2/", "OpenAI"),
        _product("a2", days[0], "https://www.anthropic.com/news/t2", "Anthropic"),
    ]
    fwd = build_report(
        dict(start_day=days[0], end_day=days[1], nights=nights, news=fwd_news, news_complete=True)
    )
    rev = build_report(
        dict(
            start_day=days[0],
            end_day=days[1],
            nights=nights,
            news=list(reversed(fwd_news)),
            news_complete=True,
        )
    )
    assert fwd == rev
    div = fwd["diversity"]
    assert div["by_issuer"] == {"Anthropic": 2, "OpenAI": 2}
    assert div["top_issuer"] == "Anthropic"
    assert div["top_issuer_count"] == 2
    assert div["identified_known_issuer_total"] == 4
    assert div["top_issuer_share"] == pytest.approx(0.5)
    assert div["other_issuers_count"] == 2

    # Identified announcements whose issuers are all unknown -> denominator 0 -> None share.
    all_unknown = build_report(
        dict(
            start_day=days[0],
            end_day=days[1],
            nights={days[0]: _night(0, 2), days[1]: _night(0, 0)},
            news=[
                _product(
                    "z1",
                    days[0],
                    "https://codezine.jp/article/detail/1",
                    "CodeZine",
                    rights=dict(press="codezine", source_kind="report"),
                ),
                _product(
                    "z2",
                    days[0],
                    "https://publickey1.jp/blog/26/1.html",
                    "Publickey",
                    rights=dict(press="publickey", source_kind="report"),
                ),
            ],
            news_complete=True,
        )
    )
    zdiv = all_unknown["diversity"]
    assert zdiv["unique_identified_total"] == 2
    assert zdiv["identified_known_issuer_total"] == 0
    assert zdiv["unknown_issuer_count"] == 2
    assert zdiv["issuer_count"] == 0
    assert zdiv["top_issuer"] is None
    assert zdiv["top_issuer_count"] == 0
    assert zdiv["top_issuer_share"] is None
    assert zdiv["other_issuers_count"] == 0


def test_lectures_topics_pre_dedup_and_unidentified_routes():
    days = ["2026-12-18", "2026-12-19"]
    p1 = _paper("l1", days[0], "https://arxiv.org/abs/2612.11111v1", primary=2, topic="K02")
    p1["item"]["related"] = [5, 99, "bad"]
    p2 = _paper("l2", days[0], "https://arxiv.org/abs/2612.11111v1", primary=2, topic="K02")
    p2["item"]["related"] = [6]
    unid = _product(
        "unid-1",
        days[0],
        "https://durabilitycurve.com/chart/",
        "Durability Credit",
        rights=dict(record_grant="rg-secret-1", source_kind="release_record"),
        routes=["durability"],
        primary=7,
        topic="K07",
    )
    assisted = _product(
        "as-1",
        days[0],
        "https://openai.com/index/as-1/",
        "OpenAI",
        origin="assisted",
        primary=1,
        topic="K01",
    )
    manual_row = dict(
        sk="man-1",
        run_id="grant-canary-secret-1",
        due=days[0],
        state="READY",
        release=dict(rights=dict(source_kind="official")),
        item=dict(url="https://openai.com/index/man-1/", source="OpenAI", primary=3, topic="K03"),
    )
    other_run = _paper(
        "oth-1",
        days[0],
        "https://arxiv.org/abs/2612.33333v1",
        run_id="other-run",
        primary=4,
        topic="K04",
    )
    unmeasured_day = _paper(
        "unm-1",
        days[1],
        "https://arxiv.org/abs/2612.22222v1",
        primary=8,
        topic="K08",
    )

    report = build_report(
        dict(
            start_day=days[0],
            end_day=days[1],
            nights={
                days[0]: _night(2, 1, assisted=1),
                days[1]: _night(1, 0, state="FAILED"),
            },
            news=[p1, p2, unid, assisted, manual_row, other_run, unmeasured_day],
            news_complete=True,
        )
    )
    div = report["diversity"]
    assert div["scope"] == "partial"
    assert div["unique_identified_total"] == 1
    assert div["unidentified_identity_count"] == 1
    assert div["total_unique_all"] == 2
    assert div["by_issuer"] == {"arXiv": 1}
    assert div["by_medium"] == {"paper": 1}
    assert div["by_route"] == {"arxiv": 1, "durability": 1}
    # Pre-dedup rows on measured days only; invalid related lectures excluded.
    assert report["lectures"] == {"2": 2, "5": 1, "6": 1, "7": 1}
    assert report["topics"] == {"K02": 2, "K07": 1}


def test_aggregate_measured_diversity_contract_and_immutability():
    import copy

    days = ["2026-12-18", "2026-12-19"]
    expected_keys = [
        "scope",
        "unique_identified_total",
        "identified_known_issuer_total",
        "unknown_issuer_count",
        "unidentified_identity_count",
        "total_unique_all",
        "issuer_count",
        "top_issuer",
        "top_issuer_count",
        "top_issuer_share",
        "other_issuers_count",
        "by_issuer",
        "by_medium",
        "by_route",
    ]
    news = [
        _paper("p1", days[0], "https://arxiv.org/abs/2612.00001v1"),
        _product("r1", days[0], "https://openai.com/index/r1/", "OpenAI"),
    ]
    snapshot = copy.deepcopy(news)

    undetermined, lec_none, top_none = _aggregate_measured_diversity(
        news,
        determinable=False,
        measured_date_set=set(days),
        window_run_id="grant-canary-secret-1",
        measured_days=2,
        total_days=2,
    )
    assert list(undetermined) == expected_keys
    assert undetermined["scope"] == "none"
    assert all(undetermined[k] is None for k in expected_keys[1:])
    assert lec_none is None and top_none is None
    assert news == snapshot

    partial, lec_p, top_p = _aggregate_measured_diversity(
        news,
        determinable=True,
        measured_date_set={days[0]},
        window_run_id="grant-canary-secret-1",
        measured_days=1,
        total_days=2,
    )
    assert list(partial) == expected_keys
    assert partial["scope"] == "partial"
    assert partial["unique_identified_total"] == 2
    assert lec_p == {"2": 1, "7": 1}
    assert top_p == {"K02": 1, "K07": 1}
    assert news == snapshot


@pytest.mark.parametrize("state", ["PUBLISHED", "HIDDEN"])
@pytest.mark.parametrize("complete", [True, False])
def test_an_issue_without_articles_is_compared_with_those_of_its_day(state, complete):
    """By the permission and the day of publication only, whatever run it came from."""
    payload = dict(_seven_day_fixture(), news_complete=complete)
    day, (row, *rest) = payload["start_day"], payload["news"]
    grant = row["run_id"]
    row = dict(row, state=state, grant=grant, listed=day, rank=1)
    before, own = "2026-12-17", dict(grant=grant)
    assert day == "2026-12-18"

    def first(row, issue, **changes):
        report = build_report(dict(payload, news=[row, *rest], issues={day: issue}, **changes))
        return report["days"][0]["published"], report["days"][0]["low_publication"]

    for old in (dict(own, ids=[]), dict(own, ids=[], seals=[])):
        for found in (
            row,
            dict(row, archived_at=1),
            dict(row, due=before),
            dict(row, run_id="other"),
            dict(row, run_id="other", due=before),
        ):
            assert first(found, old) == (None, None)
        for other in (
            {k: v for k, v in row.items() if k != "listed"},
            dict(row, listed=before),
            dict(row, listed=[day]),
            dict(row, state="APPROVED"),
            dict(row, grant="other"),
            dict(row, grant=[grant]),
            {k: v for k, v in row.items() if k != "grant"},
        ):
            assert first(other, old) == (0, True)
        for unproven in ("other", "", 7, [grant], {"a": grant}):
            assert first(row, dict(old, grant=unproven)) == (0, True)
        # No night is needed, and no other day is touched.
        assert first(row, old, nights={}) == (None, None)
        later = build_report(dict(payload, news=[row, *rest], issues={"2026-12-19": old}))
        assert later["days"][1]["published"] == 0
    nobody = {k: v for k, v in row.items() if k != "grant"}
    assert first(nobody, dict(ids=[])) == first(row, dict(ids=[])) == (0, True)
    assert first(row, dict(own, ids=[row["sk"]])) == (1, True)


def test_a_damaged_issue_has_no_known_number_of_articles():
    payload = _seven_day_fixture()
    day = payload["start_day"]
    for issue, number in [
        (dict(ids=["a", "b"]), 2),
        (dict(ids=["a", "b"], seals=["s", "t"]), 2),
        (dict(ids=["a", "b"], seals=["s"]), None),
        (dict(ids=["a", "a"], seals=["s", "t"]), None),
        (dict(ids=[], seals=["s"]), None),
    ]:
        first = build_report(dict(payload, issues={day: issue}))["days"][0]
        assert first["published"] == number
        assert first["low_publication"] is (None if number is None else True)
