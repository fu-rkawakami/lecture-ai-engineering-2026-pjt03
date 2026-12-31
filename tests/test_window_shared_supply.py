"""Offline tests for Issue #69: Window-backed shared_daily supply separation."""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest
from test_early_harvest import ir, issue
from test_early_operations import isolated as isolated
from test_operations import ROOT, mock_services, wake
from test_operations import env as env

from pjt03.adapters import models
from pjt03.adapters.feed_http import HttpsFeed
from pjt03.common.clock import JST, millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.daily import early
from pjt03.daily.calls import Calls, Pause
from pjt03.daily.desk import Desk, minute
from pjt03.daily.policy import OWNER_POLICY, OWNER_STOP
from pjt03.operations import discovery, manual, shared_io, shared_run
from pjt03.operations.owner_window import Window, prepare
from pjt03.run_control.allocations import breakdown
from pjt03.run_control.costs import (
    LUNA,
    SOL,
    Attempt,
    Budget,
    TerminalHold,
    Usage,
    draft_slot_key,
    owner_window_supply,
    scheduled_editorial,
)

REAL_DAY = "2026-12-27"
VIRTUAL_START = manual.START  # 2026-12-18
VIRTUAL_DUE = (VIRTUAL_START + timedelta(days=1)).isoformat()  # 2026-12-19


def _setup_window_shared(
    isolated,
    monkeypatch,
    *,
    real_at: datetime | None = None,
    start_time: datetime | None = None,
    policy_override: str | None = None,
):
    base, clock = isolated
    clock.at = real_at or datetime(2026, 12, 27, 10, 0, tzinfo=JST)
    monkeypatch.setenv("OWNER_WINDOW_ID", "b" * 32)
    win = Window(base)
    data = dict(
        base.get("CONTROL", "PERMISSION")["data"],
        policy_id=OWNER_POLICY,
        expires_at=OWNER_STOP.isoformat(),
        limit_micro_usd=3_500_000,
        google_paid=False,
    )
    routes = dict(
        routes=["durability"],
        metadata=True,
        policy_id="test",
        until=millis(OWNER_STOP),
        min_interval_s=3600,
        search_bounds_verified=False,
    )
    prepare(win, clock, "owner", permit_data=data, routes=routes, bulletins=[])
    clock.at += timedelta(seconds=1)
    shared_run.start(win, clock, "owner")
    run = manual.current(win, clock, "owner")
    if policy_override is not None:
        win.commit(dict(run.marker, policy_day=policy_override))
        run = manual.current(win, clock, "owner")
    shared_run.move(run, start_time or minute(run.day, 18, 3))
    run = manual.current(win, clock, "owner")
    monkeypatch.setattr(discovery, "discover", lambda d, day, papers: papers())
    monkeypatch.setattr(
        discovery,
        "collect_releases",
        lambda d, day, events: ([], {}, {e.event_id: ["arxiv"] for e in events}),
    )
    monkeypatch.setattr(discovery, "finish_batch", lambda *a, **kw: 0)
    monkeypatch.setattr(discovery, "verify_pending", lambda *a, **kw: None)
    return base, clock, win, run


def _setup_non_window_shared(isolated, *, real_at: datetime | None = None):
    base, clock = isolated
    clock.at = real_at or datetime(2026, 12, 26, 10, 0, tzinfo=JST)
    shared_run.start(base, clock, "owner")
    run = manual.current(base, clock, "owner")
    shared_run.move(run, minute(run.day, 16, 0))
    run = manual.current(base, clock, "owner")
    return base, clock, run


def _n_papers(store_and_sim, monkeypatch, count: int):
    _, sim_clock = store_and_sim
    calls = mock_services(store_and_sim, monkeypatch)
    sample = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_text())[0]

    def feed(self, source, headers):
        at = sim_clock.at - timedelta(days=max(0, sim_clock.at.weekday() - 4))
        return issue(
            *(
                ir(
                    paper=f"2612.{90000 + i:05d}",
                    at=at,
                    title=sample["title"] + f" Study {i}",
                    abstract=" ".join(sample["facts"]),
                )
                for i in range(1, count + 1)
            ),
            at=at,
        )

    monkeypatch.setattr(HttpsFeed, "get", feed)
    return calls


def test_window_shared_daily_drafts_beyond_six_on_real_cost_day(isolated, monkeypatch):
    base, _, win, run = _setup_window_shared(isolated, monkeypatch)
    store, sim, _ = shared_run.session(run)
    calls = _n_papers((store, sim), monkeypatch, 8)

    result = shared_run.execute(run)
    night = store.get("NIGHT", VIRTUAL_DUE)
    # Synthetic paper-only mock leaves durability board unconfirmed (DISCOVERY_PARTIAL).
    assert result["state"] == "PARTIAL"
    assert night["reason"] == "DISCOVERY_PARTIAL"
    assert night["held"] == 0 and night["technical"] == 0
    assert night["counts"] == {"DRAFT": 8}
    assert {k: calls.count(k) for k in ("select", "article", "check", "question")} == dict(
        select=8, article=8, check=8, question=8
    )

    news = list(store.query("NEWS", ""))
    reviews = list(store.query("REVIEW", ""))
    assert len(news) == 8
    assert all(row["state"] == "READY" for row in news)
    assert not any(r["reason"] == "DRAFT_LIMIT" for r in reviews)
    assert len(store.get("PROBE#" + VIRTUAL_DUE, "DEV_DRAFTS")["events"]) == 8
    assert not store.get("PROBE#" + VIRTUAL_DUE, "DRAFTS")
    assert not store.get("CACHE", "SPARES#" + VIRTUAL_DUE)

    # Real-day development cost ledger only; virtual day and normal ledger stay untouched.
    total_real = store.get("PROBE_DAY#" + REAL_DAY, "TOTAL")
    expected_spend = 8 * (LUNA.micros(300, 155) * 2 + SOL.micros(300, 155) * 2)
    assert total_real["spent_micro_usd"] == expected_spend
    assert total_real["reserved_micro_usd"] == 0
    assert total_real["allocation"]["development"]["openai"] == dict(
        spent=expected_spend, reserved=0
    )
    assert not store.get("PROBE_DAY#" + str(VIRTUAL_START), "TOTAL")
    assert not base.get("PROBE_DAY#" + REAL_DAY, "TOTAL")
    assert not list(base.query("NEWS", ""))


def test_window_shared_daily_caps_at_20_and_refills_after_rejection(isolated, monkeypatch):
    _, _, win, run = _setup_window_shared(isolated, monkeypatch)
    store, sim, permit = shared_run.session(run)
    calls = _n_papers((store, sim), monkeypatch, 22)

    res1 = shared_run.execute(run)
    night1 = store.get("NIGHT", VIRTUAL_DUE)
    assert res1["state"] == "PARTIAL"
    assert night1["reason"] == "DISCOVERY_PARTIAL"
    assert night1["held"] == 0 and night1["technical"] == 0
    assert night1["counts"] == {"DRAFT": 20, "DEFERRED": 2}
    assert {k: calls.count(k) for k in ("select", "article", "check", "question")} == dict(
        select=22, article=20, check=20, question=20
    )
    news = list(store.query("NEWS", ""))
    reviews = list(store.query("REVIEW", ""))
    spares = store.get("CACHE", "SPARES#" + VIRTUAL_DUE)
    assert len(news) == 20 and all(row["state"] == "READY" for row in news)
    assert len(store.get("PROBE#" + VIRTUAL_DUE, "DEV_DRAFTS")["events"]) == 20
    assert len(spares["entries"]) == 2
    assert sum(r["state"] == "DEFERRED" and r["reason"] == "DRAFT_LIMIT" for r in reviews) == 2

    # Without rejection, follow-up does not pull any spare; _night returns existing PARTIAL.
    shared_run.move(run, minute(run.day, 18, 18))
    run = manual.current(win, isolated[1], "owner")
    calls.clear()
    assert shared_run.execute(run)["state"] == "PARTIAL"
    assert calls == []
    assert len(store.get("CACHE", "SPARES#" + VIRTUAL_DUE)["entries"]) == 2

    # Reject one READY item; next wake refills rank 21 via _refill.
    first = news[0]
    store, sim, permit = shared_run.session(run)
    with shared_io.isolated(store, sim, None):
        Desk(store, sim, permit).decide(
            first["sk"], first["revision"], "reject", "test reject", confirmed=True
        )
    shared_run.move(run, minute(run.day, 18, 33))
    run = manual.current(win, isolated[1], "owner")
    calls.clear()
    assert shared_run.execute(run)["state"] == "DONE"
    assert {k: calls.count(k) for k in ("select", "article", "check", "question")} == dict(
        select=0, article=1, check=1, question=1
    )
    news_after = list(store.query("NEWS", ""))
    assert sum(r["state"] == "REJECTED" for r in news_after) == 1
    assert sum(r["state"] == "READY" for r in news_after) == 20
    assert len(store.get("PROBE#" + VIRTUAL_DUE, "DEV_DRAFTS")["events"]) == 21
    assert len(store.get("CACHE", "SPARES#" + VIRTUAL_DUE)["entries"]) == 1

    # Approve all 20 READY items; publication_limit is None so all 20 publish into isolated ledger.
    store2, sim2, permit2 = shared_run.session(run)
    with shared_io.isolated(store2, sim2, None):
        desk = Desk(store2, sim2, permit2)
        for row in desk.store.query("NEWS", ""):
            if row["state"] == "READY":
                desk.decide(
                    row["sk"],
                    row["revision"],
                    "approve",
                    "ok",
                    confirmed=True,
                    confirmed_article_format="legacy",
                )
    target = run.day + timedelta(days=1)
    assert manual.advance(win, isolated[1], "owner", target)["state"] == "PUBLISHED"
    issue_row = store2.get("ISSUE", str(target))
    assert len(issue_row["ids"]) == 20
    assert issue_row["publication_snapshot"]["publication_limit"] is None


def test_window_shared_daily_stops_on_dev_budget_and_keeps_unknown_reserved(isolated, monkeypatch):
    _, clock, win, run = _setup_window_shared(isolated, monkeypatch)
    store, sim, permit = shared_run.session(run)
    calls = _n_papers((store, sim), monkeypatch, 8)

    # Seed one unresolved UNKNOWN reservation consuming nearly all of the 40% dev cap (1,400,000).
    # Leave room for all 8 selects + 6 draft cycles, but not the 7th article reservation.
    with shared_io.isolated(store, sim, None):
        dev_cap = breakdown({}, 3_500_000, day=REAL_DAY)["openai"]["development_limit"]
    assert dev_cap == 1_400_000
    per_select = LUNA.micros(300, 155)
    per_draft_cycle = per_select + SOL.micros(300, 155) * 2
    article_reserve = SOL.micros(8192, 16384)
    # After 8 selects + 6 full draft cycles, remaining must be < article_reserve (180,224).
    spent_after_6 = 8 * per_select + 6 * per_draft_cycle
    unknown_reserved = dev_cap - spent_after_6 - (article_reserve - 1)
    store.commit(
        dict(
            pk="PROBE_DAY#" + REAL_DAY,
            sk="TOTAL",
            limit_micro_usd=3_500_000,
            spent_micro_usd=0,
            reserved_micro_usd=unknown_reserved,
            providers={"openai": dict(spent=0, reserved=unknown_reserved)},
            allocation={"development": {"openai": dict(spent=0, reserved=unknown_reserved)}},
        )
    )

    res = shared_run.execute(run)
    assert res["state"] == "WAITING"
    night = store.get("NIGHT", VIRTUAL_DUE)
    assert night["reason"] == "BUDGET_BLOCKED"
    # Wait: the 7th article reservation failed with BUDGET_BLOCKED (not DRAFT_LIMIT).
    assert calls.count("select") == 8
    assert calls.count("article") == 6
    total = store.get("PROBE_DAY#" + REAL_DAY, "TOTAL")
    assert total["reserved_micro_usd"] == unknown_reserved
    assert total["spent_micro_usd"] + total["reserved_micro_usd"] <= dev_cap
    assert total["allocation"]["development"]["openai"]["reserved"] == unknown_reserved


def test_window_real_day_rollover_cancels_before_send_and_settles_sent_on_original_day(
    isolated, monkeypatch
):
    # Case A: real JST date rolls over between reserve and send_once -> cancel, 0 sends.
    _, clock, win, run = _setup_window_shared(
        isolated,
        monkeypatch,
        real_at=datetime(2026, 12, 27, 23, 59, 58, tzinfo=JST),
    )
    store, sim, permit = shared_run.session(run)
    calls = _n_papers((store, sim), monkeypatch, 1)
    orig_send = models.send_once
    sent_count = 0

    def rollover_before_send(*args, **kwargs):
        nonlocal sent_count
        sent_count += 1
        return orig_send(*args, **kwargs)

    orig_reserve = Budget.reserve

    def advance_after_reserve(self, *args, **kwargs):
        ticket = orig_reserve(self, *args, **kwargs)
        clock.at = datetime(2026, 12, 28, 0, 0, 1, tzinfo=JST)
        return ticket

    monkeypatch.setattr(models, "send_once", rollover_before_send)
    monkeypatch.setattr(Budget, "reserve", advance_after_reserve)
    res = shared_run.execute(run)
    assert res["state"] == "WAITING"
    assert store.get("NIGHT", VIRTUAL_DUE)["reason"] == "RESERVATION_DAY_CHANGED"
    assert sent_count == 0
    assert calls.count("select") == 0
    t27 = store.get("PROBE_DAY#2026-12-27", "TOTAL")
    assert t27["reserved_micro_usd"] == 0 and t27["spent_micro_usd"] == 0
    assert not store.get("PROBE_DAY#2026-12-28", "TOTAL")

    # Natural resume attempts at virtual 18:18 and 18:33 without manual state reset.
    monkeypatch.setattr(Budget, "reserve", orig_reserve)
    shared_run.move(run, minute(run.day, 18, 18))
    run = manual.current(win, clock, "owner")
    res_1818 = shared_run.execute(run)
    shared_run.move(run, minute(run.day, 18, 33))
    run = manual.current(win, clock, "owner")
    res_1833 = shared_run.execute(run)
    assert res_1818["state"] == "PARTIAL"
    assert store.get("NIGHT", VIRTUAL_DUE)["reason"] == "DISCOVERY_PARTIAL"
    assert res_1833["state"] == "PARTIAL"
    assert sent_count == 4
    assert {k: calls.count(k) for k in ("select", "article", "check", "question")} == dict(
        select=1, article=1, check=1, question=1
    )
    t27_after = store.get("PROBE_DAY#2026-12-27", "TOTAL")
    assert t27_after["reserved_micro_usd"] == 0 and t27_after["spent_micro_usd"] == 0
    t28 = store.get("PROBE_DAY#2026-12-28", "TOTAL")
    expected_28 = LUNA.micros(300, 155) * 2 + SOL.micros(300, 155) * 2
    assert t28["spent_micro_usd"] == expected_28 and t28["reserved_micro_usd"] == 0
    cancel_records = list(store.query("PROBE#" + VIRTUAL_DUE, "ROLLOVER_CANCEL#"))
    assert len(cancel_records) == 1
    assert cancel_records[0]["consumed"] is True
    assert cancel_records[0]["successor_attempt_no"] == 2
    assert cancel_records[0]["reserved_cost_day"] == "2026-12-27"
    assert cancel_records[0]["observed_real_day"] == "2026-12-28"
    assert cancel_records[0]["successor_cost_day"] == "2026-12-28"

    # Case B: rollover happens DURING send_once -> settles on original cost_day (2026-12-27).
    clock.at = datetime(2026, 12, 27, 23, 59, 59, tzinfo=JST)
    store2, sim2, permit2 = shared_run.session(run)
    b = Budget(store2, permit2.limit, 8192, 16384)
    with shared_io.isolated(store2, sim2, None):
        ticket = b.reserve(
            VIRTUAL_START + timedelta(days=1),
            sim2.now(),
            "c" * 64,
            "article",
            "h" * 64,
            route=SOL,
            simulated=False,
            repair_phase="initial",
        )
        clock.at = datetime(2026, 12, 28, 0, 0, 1, tzinfo=JST)
        b.settle(ticket, sim2.now(), "DONE", usage=Usage(300, 150, 5, 0, 0))
    settled_27 = store2.get("PROBE_DAY#2026-12-27", "TOTAL")
    assert settled_27["spent_micro_usd"] == SOL.micros(300, 155)
    assert settled_27["reserved_micro_usd"] == 0
    settled_28 = store2.get("PROBE_DAY#2026-12-28", "TOTAL")
    assert settled_28["spent_micro_usd"] == expected_28 and settled_28["reserved_micro_usd"] == 0


@pytest.mark.parametrize("stop_mode", ["dev_stop", "provider_stop", "paused", "expired"])
def test_window_pre_send_rechecks_stop_pause_expiry_and_indeterminate_scope(
    isolated, monkeypatch, stop_mode
):
    base, clock, win, run = _setup_window_shared(isolated, monkeypatch)
    store, sim, _ = shared_run.session(run)
    _n_papers((store, sim), monkeypatch, 1)
    send_calls = 0

    def fail_if_sent(*args, **kwargs):
        nonlocal send_calls
        send_calls += 1
        raise AssertionError("send_once must not be called")

    orig_reserve = Budget.reserve

    def mutate_after_reserve(self, *args, **kwargs):
        ticket = orig_reserve(self, *args, **kwargs)
        if stop_mode == "dev_stop":
            existing = store.get("PROBE_STOP", "dev_openai")
            store.commit(dict(existing, stopped=True, reason="COST_OVERRUN"))
        elif stop_mode == "provider_stop":
            existing = store.get("PROBE_STOP", "openai")
            store.commit(dict(existing, stopped=True, reason="AUTH_BLOCKED"))
        elif stop_mode == "paused":
            row = win.get("SETUP", "READY")
            row["paused"] = True
            win.commit(row)
        elif stop_mode == "expired":
            clock.at = OWNER_STOP
        return ticket

    monkeypatch.setattr(models, "send_once", fail_if_sent)
    monkeypatch.setattr(Budget, "reserve", mutate_after_reserve)
    with shared_io.isolated(store, sim, None):
        from pjt03.daily.desk import Desk
        from pjt03.daily.inbox import collect
        from pjt03.reader.contract import ApiError

        desk = Desk(store, sim, shared_run.session(run)[2])
        event = collect(store, sim.now(), purpose="early", grant=desk.permit.grant)[0]
        call_obj = Calls(desk, VIRTUAL_START + timedelta(days=1), night_papers=True)
        if stop_mode in ("dev_stop", "provider_stop"):
            expected_reason = "ROUTE_BLOCKED" if stop_mode == "dev_stop" else "AUTH_BLOCKED"
            with pytest.raises(Hold, match=expected_reason):
                call_obj(event, "select", lectures=list(range(1, 14)), topics={})
            total = store.get("PROBE_DAY#" + REAL_DAY, "TOTAL")
            assert total["reserved_micro_usd"] == 0 and total["spent_micro_usd"] == 0
        else:
            # Mutated/expired Window fails closed before send (ApiError from Scoped check).
            with pytest.raises((Hold, ApiError)):
                call_obj(event, "select", lectures=list(range(1, 14)), topics={})
            if stop_mode == "expired":
                raw_total = base.get(store.prefix + "PROBE_DAY#" + REAL_DAY, "TOTAL")
                assert raw_total["reserved_micro_usd"] > 0
                assert raw_total["spent_micro_usd"] == 0
    assert send_calls == 0


def test_indeterminate_owner_window_scope_fails_closed(isolated, monkeypatch):
    base, clock, win, run = _setup_window_shared(isolated, monkeypatch)
    store, sim, permit = shared_run.session(run)
    due = VIRTUAL_START + timedelta(days=1)

    # Wrong day inside owner_window_supply -> ROUTE_DENIED.
    b = Budget(store, permit.limit, 8192, 16384)
    with shared_io.isolated(store, sim, None):
        with owner_window_supply(store, due, phase="initial"):
            with pytest.raises(Hold, match="ROUTE_DENIED"):
                b.reserve(
                    due + timedelta(days=1),
                    sim.now(),
                    "d" * 64,
                    "article",
                    "x" * 64,
                    route=SOL,
                    simulated=False,
                    repair_phase="initial",
                )

    # Missing rehearsal ContextVar -> ROUTE_DENIED.
    with pytest.raises(Hold, match="ROUTE_DENIED"):
        with owner_window_supply(store, due, phase="initial"):
            pass

    # Corrupted policy_day in marker -> PERMISSION_CHANGED.
    bad_marker = dict(run.marker, policy_day="not-a-date")
    win.commit(bad_marker)
    bad_run = manual.current(win, clock, "owner")
    bad_store, bad_sim, _ = shared_run.session(bad_run)
    with shared_io.isolated(bad_store, bad_sim, None):
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            with owner_window_supply(bad_store, due, phase="initial"):
                pass


def test_window_interruption_resume_and_concurrent_reservation_no_double_send_or_overbudget(
    isolated, monkeypatch
):
    _, clock, win, run = _setup_window_shared(isolated, monkeypatch)
    store, sim, permit = shared_run.session(run)
    calls = _n_papers((store, sim), monkeypatch, 8)

    # Interrupt right before the 4th check; resume must finish 4..8 with exactly 8 article sends.
    orig_call = Calls.__call__
    seen_checks = 0

    def pause_on_fourth_check(self, event, stage, **fields):
        nonlocal seen_checks
        if stage == "check":
            seen_checks += 1
            if seen_checks == 4:
                raise Pause("TIME_SLICE")
        return orig_call(self, event, stage, **fields)

    with monkeypatch.context() as patch:
        patch.setattr(Calls, "__call__", pause_on_fourth_check)
        assert shared_run.execute(run)["state"] == "WAITING"
    assert len(store.get("PROBE#" + VIRTUAL_DUE, "DEV_DRAFTS")["events"]) == 4
    shared_run.move(run, minute(run.day, 18, 18))
    run = manual.current(win, clock, "owner")
    res_resume = shared_run.execute(run)
    night_resume = store.get("NIGHT", VIRTUAL_DUE)
    assert res_resume["state"] == "PARTIAL"
    assert night_resume["reason"] == "DISCOVERY_PARTIAL"
    assert night_resume["held"] == 0 and night_resume["technical"] == 0
    assert calls.count("article") == 8
    assert len(store.get("PROBE#" + VIRTUAL_DUE, "DEV_DRAFTS")["events"]) == 8

    # Concurrent reservation on the SAME (day, event_id, "article") -> RESERVATION_CONFLICT.
    store2, sim2, permit2 = shared_run.session(run)
    b = Budget(store2, permit2.limit, 8192, 16384)
    due = VIRTUAL_START + timedelta(days=1)
    orig_commit = store2.commit

    def interleave_same(*rows, **conds):
        monkeypatch.setattr(store2, "commit", orig_commit)
        b.reserve(
            due,
            sim2.now(),
            "e" * 64,
            "article",
            "h" * 64,
            route=SOL,
            simulated=False,
            repair_phase="initial",
        )
        orig_commit(*rows, **conds)

    with shared_io.isolated(store2, sim2, None):
        with owner_window_supply(store2, due, phase="initial"):
            monkeypatch.setattr(store2, "commit", interleave_same)
            with pytest.raises(Hold, match="RESERVATION_CONFLICT"):
                b.reserve(
                    due,
                    sim2.now(),
                    "e" * 64,
                    "article",
                    "h" * 64,
                    route=SOL,
                    simulated=False,
                    repair_phase="initial",
                )
    assert len(list(store2.query("PROBE#" + VIRTUAL_DUE, "TRY#"))) >= 1

    # Concurrent reservation for the LAST slot in development budget -> no overbudget.
    with shared_io.isolated(store2, sim2, None):
        dev_cap = breakdown({}, 3_500_000, day=REAL_DAY)["openai"]["development_limit"]
    assert dev_cap == 1_400_000
    one_res = SOL.micros(8192, 16384)
    prior_spent = dev_cap - one_res
    existing_total = store2.get("PROBE_DAY#" + REAL_DAY, "TOTAL")
    store2.commit(
        dict(
            existing_total,
            limit_micro_usd=3_500_000,
            spent_micro_usd=prior_spent,
            reserved_micro_usd=0,
            providers={"openai": dict(spent=prior_spent, reserved=0)},
            allocation={"development": {"openai": dict(spent=prior_spent, reserved=0)}},
        )
    )

    def interleave_last_budget(*rows, **conds):
        monkeypatch.setattr(store2, "commit", orig_commit)
        b.reserve(
            due,
            sim2.now(),
            "1" * 64,
            "article",
            "a" * 64,
            route=SOL,
            simulated=False,
            repair_phase="initial",
        )
        orig_commit(*rows, **conds)

    with shared_io.isolated(store2, sim2, None):
        with owner_window_supply(store2, due, phase="initial"):
            monkeypatch.setattr(store2, "commit", interleave_last_budget)
            with pytest.raises(Hold, match="RESERVATION_CONFLICT"):
                b.reserve(
                    due,
                    sim2.now(),
                    "2" * 64,
                    "article",
                    "b" * 64,
                    route=SOL,
                    simulated=False,
                    repair_phase="initial",
                )
    total_after = store2.get("PROBE_DAY#" + REAL_DAY, "TOTAL")
    assert total_after["spent_micro_usd"] + total_after["reserved_micro_usd"] == dev_cap


def test_out_of_scope_routes_keep_six_draft_limit(isolated, monkeypatch):
    # 1. Non-Window shared_daily (policy_day=2026-12-27) keeps 6-draft cap on initial and refill.
    base, clock, run = _setup_non_window_shared(isolated)
    store, sim, permit = shared_run.session(run)
    calls = _n_papers((store, sim), monkeypatch, 8)
    assert shared_run.execute(run)["state"] == "DONE"
    assert calls.count("article") == 6
    news = list(store.query("NEWS", ""))
    assert len(news) == 6
    assert len(store.get("PROBE#" + VIRTUAL_DUE, "DEV_DRAFTS")["events"]) == 6
    assert sum(r["reason"] == "DRAFT_LIMIT" for r in store.query("REVIEW", "")) == 2
    with shared_io.isolated(store, sim, None):
        Desk(store, sim, permit).decide(
            news[0]["sk"], news[0]["revision"], "reject", "no", confirmed=True
        )
    shared_run.move(run, minute(run.day, 16, 15))
    run = manual.current(base, clock, "owner")
    calls.clear()
    assert shared_run.execute(run)["state"] == "DONE"
    assert calls.count("article") == 0


def test_window_old_policy_day_and_direct_dev_calls_keep_six_limit(isolated, monkeypatch):
    # 2. Window shared_daily with policy_day=2026-12-24 (< SUPPLY_EDITION) stops at 6, SPARES=0.
    _, clock, win, run = _setup_window_shared(isolated, monkeypatch, policy_override="2026-12-24")
    store, sim, permit = shared_run.session(run)
    calls = _n_papers((store, sim), monkeypatch, 8)
    assert shared_run.execute(run)["state"] == "PARTIAL"
    assert store.get("NIGHT", VIRTUAL_DUE)["counts"] == {"DRAFT": 6, "DEFERRED": 2}
    assert calls.count("article") == 6
    assert len(store.get("PROBE#" + VIRTUAL_DUE, "DEV_DRAFTS")["events"]) == 6
    assert not store.get("CACHE", "SPARES#" + VIRTUAL_DUE)

    # 3. Direct standalone Budget.reserve outside owner_window_supply stops at 7th with DRAFT_LIMIT.
    due = VIRTUAL_START + timedelta(days=1)
    b = Budget(store, permit.limit, 8192, 16384)
    with shared_io.isolated(store, sim, None):
        with pytest.raises(Hold, match="DRAFT_LIMIT"):
            b.reserve(
                due,
                sim.now(),
                "9" * 64,
                "article",
                "h" * 64,
                route=SOL,
                simulated=False,
                repair_phase="initial",
            )


def test_window_owner_supply_rejects_rewrite_and_simulated(isolated, monkeypatch):
    base, clock, win, run = _setup_window_shared(isolated, monkeypatch)
    store, sim, permit = shared_run.session(run)
    due = VIRTUAL_START + timedelta(days=1)
    b = Budget(store, permit.limit, 8192, 16384)
    # Seed 6 events in DEV_DRAFTS so the 7th triggers DRAFT_LIMIT unless exempt.
    store.commit(
        dict(pk="PROBE#" + VIRTUAL_DUE, sk="DEV_DRAFTS", events=[f"{i}" * 64 for i in range(6)])
    )
    # Rewrite row for 7th event.
    eid = "a" * 64
    store.commit(
        dict(
            pk="NEWS",
            sk=eid,
            state="REWRITE",
            rewrite_version=1,
            rewrite_used=True,
            due=VIRTUAL_DUE,
            grant=permit.grant,
            review_until=millis(minute(due, 7, 15)) // 1000,
        )
    )
    with shared_io.isolated(store, sim, None):
        with owner_window_supply(store, due, phase="initial"):
            with pytest.raises(Hold, match="DRAFT_LIMIT"):
                b.reserve(
                    due,
                    sim.now(),
                    eid,
                    "article",
                    "r" * 64,
                    route=LUNA,
                    simulated=False,
                    rewrite_version=1,
                )
            with pytest.raises(Hold, match="ROUTE_DENIED"):
                b.reserve(
                    due,
                    sim.now(),
                    "b" * 64,
                    "article",
                    "r" * 64,
                    route=SOL,
                    simulated=True,
                )
            # Also verify regular early 2026-12-24 stays capped at 6.
    base_clock = isolated[1]
    base_clock.at = early.START.replace(day=23, hour=16)
    _n_papers((base, base_clock), monkeypatch, 8)
    dec = models.decode_reply
    rejected = 0

    def reject_first_two(route, reply):
        nonlocal rejected
        text, usage = dec(route, reply)
        obj = json.loads(text)
        if "claims" in obj and rejected < 2:
            obj["claims"][0]["verdicts"][0]["verdict"] = "不足"
            rejected += 1
        return json.dumps(obj, ensure_ascii=False), usage

    monkeypatch.setattr(models, "decode_reply", reject_first_two)
    assert wake((base, base_clock)) == "DONE"
    assert len(base.get("PROBE#2026-12-24", "DRAFTS")["events"]) == 6


def test_scheduled_retry_at_not_delayed_by_dev_stop_while_window_respects_dev_stop(
    isolated, monkeypatch
):
    from pjt03.daily.inbox import collect
    from pjt03.operations import runtime

    base, clock = isolated
    clock.at = early.START.replace(day=26, hour=16, minute=0)
    _n_papers((base, clock), monkeypatch, 1)
    permit = runtime.active(base, clock.now())
    desk = Desk(base, clock, permit)
    event = collect(base, clock.now(), purpose="early", grant=permit.grant)[0]
    short_retry_at = millis(clock.at) + 60_000
    long_retry_at = millis(clock.at) + 3_600_000
    base.commit(
        dict(pk="PROBE_STOP", sk="openai", stopped=False, retry_at=short_retry_at),
        dict(pk="PROBE_STOP", sk="dev_openai", stopped=False, retry_at=long_retry_at),
    )

    # Scheduled non-Window path: RETRY_BLOCKED uses only PROBE_STOP/openai retry_at.
    date_due = clock.at.date() + timedelta(days=1)
    call_obj = Calls(desk, date_due, night_papers=True)
    with pytest.raises(Pause) as exc_retry:
        call_obj(event, "select", lectures=list(range(1, 14)), topics={})
    assert exc_retry.value.reason == "RETRY_BLOCKED"
    assert exc_retry.value.retry_at == short_retry_at

    # Scheduled non-Window path: RESERVATION_CONFLICT also ignores dev_openai retry_at.
    orig_reserve = Budget.reserve

    def conflict_reserve(self, *args, **kwargs):
        raise Hold("RESERVATION_CONFLICT")

    monkeypatch.setattr(Budget, "reserve", conflict_reserve)
    with pytest.raises(Pause) as exc_conflict:
        call_obj(event, "select", lectures=list(range(1, 14)), topics={})
    assert exc_conflict.value.reason == "RESERVATION_CONFLICT"
    assert exc_conflict.value.retry_at == short_retry_at

    # Control: Window-backed shared_daily respects the longer dev_openai retry_at.
    monkeypatch.setattr(Budget, "reserve", orig_reserve)
    _, _, _, run = _setup_window_shared(isolated, monkeypatch)
    win_store, sim, win_permit = shared_run.session(run)
    _n_papers((win_store, sim), monkeypatch, 1)
    win_short = millis(sim.now()) + 60_000
    win_long = millis(sim.now()) + 3_600_000
    win_store.commit(
        dict(pk="PROBE_STOP", sk="openai", stopped=False, retry_at=win_short),
        dict(pk="PROBE_STOP", sk="dev_openai", stopped=False, retry_at=win_long),
    )
    with shared_io.isolated(win_store, sim, None):
        win_desk = Desk(win_store, sim, win_permit)
        win_event = collect(win_store, sim.now(), purpose="early", grant=win_permit.grant)[0]
        win_call = Calls(win_desk, VIRTUAL_START + timedelta(days=1), night_papers=True)
        with pytest.raises(Pause) as exc_win:
            win_call(win_event, "select", lectures=list(range(1, 14)), topics={})
        assert exc_win.value.reason == "RETRY_BLOCKED"
        assert exc_win.value.retry_at == win_long
    assert date_due == early.START.replace(day=27).date()


def _select_key(event_id: str) -> str:
    return digest(encoded([event_id, "select", None]))


def test_window_rollover_exhausts_at_three_attempts_with_terminal_hold(isolated, monkeypatch):
    _, clock, win, run = _setup_window_shared(
        isolated,
        monkeypatch,
        real_at=datetime(2026, 12, 27, 23, 59, 58, tzinfo=JST),
    )
    store, sim, _ = shared_run.session(run)
    calls = _n_papers((store, sim), monkeypatch, 1)
    orig_send = models.send_once
    sent = 0

    def fail_if_sent(*args, **kwargs):
        nonlocal sent
        sent += 1
        return orig_send(*args, **kwargs)

    orig_reserve = Budget.reserve

    def roll_each_time(self, *args, **kwargs):
        ticket = orig_reserve(self, *args, **kwargs)
        clock.at = (clock.at + timedelta(days=1)).replace(hour=0, minute=0, second=1)
        return ticket

    monkeypatch.setattr(models, "send_once", fail_if_sent)
    monkeypatch.setattr(Budget, "reserve", roll_each_time)

    # Attempt 1 (12/27 -> 12/28) and attempt 2 (12/28 -> 12/29) remain WAITING.
    r1 = shared_run.execute(run)
    assert r1["state"] == "WAITING"
    assert store.get("NIGHT", VIRTUAL_DUE)["reason"] == "RESERVATION_DAY_CHANGED"
    shared_run.move(run, minute(run.day, 18, 18))
    run = manual.current(win, clock, "owner")
    r2 = shared_run.execute(run)
    assert r2["state"] == "WAITING"
    assert store.get("NIGHT", VIRTUAL_DUE)["reason"] == "RESERVATION_DAY_CHANGED"

    # Attempt 3 (12/29 -> 12/30) hits ceiling -> RUN STOPPED, terminal HELD, no infinite WAITING.
    shared_run.move(run, minute(run.day, 18, 33))
    run = manual.current(win, clock, "owner")
    r3 = shared_run.execute(run)
    assert r3["state"] in ("DONE", "PARTIAL")
    reviews = list(store.query("REVIEW", ""))
    assert len(reviews) == 1
    assert reviews[0]["state"] == "HELD" and reviews[0]["reason"] == "RETRY_BLOCKED"
    eid = reviews[0]["sk"]
    run_row = store.get("PROBE#" + VIRTUAL_DUE, "RUN#" + _select_key(eid))
    assert run_row["status"] == "STOPPED" and run_row["attempt_no"] == 3
    assert "rollover_cancel_sk" not in run_row
    assert sent == 0 and calls == []
    for d in ("2026-12-27", "2026-12-28", "2026-12-29"):
        tot = store.get("PROBE_DAY#" + d, "TOTAL")
        assert tot["spent_micro_usd"] == 0 and tot["reserved_micro_usd"] == 0
    assert not store.get("PROBE_DAY#2026-12-30", "TOTAL")

    # A 4th wake never sends or re-enters WAITING.
    shared_run.move(run, minute(run.day, 18, 48))
    run = manual.current(win, clock, "owner")
    r4 = shared_run.execute(run)
    assert r4["state"] in ("DONE", "PARTIAL")
    assert sent == 0 and calls == []


@pytest.mark.parametrize(
    "mode",
    [
        "unapplied_exc",
        "applied_exc",
        "conflict",
        "send_exc",
        "post_initial_reserve_abort",
        "post_re_reserve_abort",
    ],
)
def test_window_rollover_commit_unknown_conflict_and_interruptions(isolated, monkeypatch, mode):
    from pjt03.adapters.dynamo import Conflict

    _, clock, win, run = _setup_window_shared(
        isolated,
        monkeypatch,
        real_at=datetime(2026, 12, 27, 23, 59, 58, tzinfo=JST),
    )
    store, sim, _ = shared_run.session(run)
    calls = _n_papers((store, sim), monkeypatch, 1)
    orig_send = models.send_once
    orig_reserve = Budget.reserve
    sent = 0

    def tracked_send(*args, **kwargs):
        nonlocal sent
        sent += 1
        if mode == "send_exc":
            raise RuntimeError("boom during send")
        return orig_send(*args, **kwargs)

    def advance_after_first_reserve(self, *args, **kwargs):
        ticket = orig_reserve(self, *args, **kwargs)
        if mode == "post_initial_reserve_abort":
            raise RuntimeError("crash right after initial reserve")
        if clock.at.date().isoformat() == "2026-12-27":
            clock.at = datetime(2026, 12, 28, 0, 0, 1, tzinfo=JST)
        elif mode == "post_re_reserve_abort":
            raise RuntimeError("crash right after successor reserve")
        return ticket

    monkeypatch.setattr(models, "send_once", tracked_send)
    monkeypatch.setattr(Budget, "reserve", advance_after_first_reserve)

    if mode in ("unapplied_exc", "applied_exc", "conflict"):
        from pjt03.adapters.dynamo import Store as BaseStore

        orig_store_commit = BaseStore.commit
        injected = False

        def intercept_commit(self, *rows, **conds):
            nonlocal injected
            if not injected and any(r.get("kind") == "PRE_SEND_DAY_ROLLOVER_CANCEL" for r in rows):
                injected = True
                if mode == "conflict":
                    raise Conflict()
                if mode == "unapplied_exc":
                    raise RuntimeError("network lost before commit")
                if mode == "applied_exc":
                    orig_store_commit(self, *rows, **conds)
                    raise RuntimeError("network lost after commit")
            return orig_store_commit(self, *rows, **conds)

        monkeypatch.setattr(BaseStore, "commit", intercept_commit)

    if mode in ("unapplied_exc", "applied_exc", "conflict"):
        res1 = shared_run.execute(run)
        assert sent == 0 and calls == []
        t27 = store.get("PROBE_DAY#2026-12-27", "TOTAL")
        if mode == "applied_exc":
            # Confirmed committed cancel -> WAITING, still 0 sends in this call; next wake sends once.
            assert res1["state"] == "WAITING"
            assert store.get("NIGHT", VIRTUAL_DUE)["reason"] == "RESERVATION_DAY_CHANGED"
            assert t27["reserved_micro_usd"] == 0 and t27["spent_micro_usd"] == 0
            monkeypatch.setattr(Budget, "reserve", orig_reserve)
            shared_run.move(run, minute(run.day, 18, 18))
            run = manual.current(win, clock, "owner")
            res2 = shared_run.execute(run)
            assert res2["state"] == "PARTIAL"
            assert sent == 4 and calls.count("select") == 1
            assert store.get("PROBE_DAY#2026-12-28", "TOTAL")["spent_micro_usd"] > 0
        else:
            # Unconfirmed / conflicted -> terminal OUTCOME_UNKNOWN/RESERVATION_CONFLICT, reservation held.
            expected = "RESERVATION_CONFLICT" if mode == "conflict" else "OUTCOME_UNKNOWN"
            assert res1["state"] in ("DONE", "PARTIAL")
            [review] = list(store.query("REVIEW", ""))
            assert review["state"] == "HELD" and review["reason"] == expected
            assert t27["reserved_micro_usd"] > 0 and t27["spent_micro_usd"] == 0
            shared_run.move(run, minute(run.day, 18, 18))
            run = manual.current(win, clock, "owner")
            shared_run.execute(run)
            assert sent == 0
    elif mode == "send_exc":
        res1 = shared_run.execute(run)
        assert res1["state"] == "WAITING"
        assert store.get("NIGHT", VIRTUAL_DUE)["reason"] == "RESERVATION_DAY_CHANGED"
        assert sent == 0
        shared_run.move(run, minute(run.day, 18, 18))
        run = manual.current(win, clock, "owner")
        res2 = shared_run.execute(run)
        assert res2["state"] in ("DONE", "PARTIAL")
        [review] = list(store.query("REVIEW", ""))
        assert review["state"] == "HELD" and review["reason"] == "OUTCOME_UNKNOWN"
        assert sent == 1
        assert store.get("PROBE_DAY#2026-12-28", "TOTAL")["reserved_micro_usd"] > 0
        shared_run.move(run, minute(run.day, 18, 33))
        run = manual.current(win, clock, "owner")
        shared_run.execute(run)
        assert sent == 1
    elif mode == "post_initial_reserve_abort":
        crash_at = minute(run.day, 18, 3)
        with pytest.raises(RuntimeError, match="crash right after initial reserve"):
            shared_run.execute(run)
        assert sent == 0
        crashed_night = store.get("NIGHT", VIRTUAL_DUE)
        assert crashed_night["state"] == "RUNNING"
        assert crashed_night["until"] > millis(crash_at)
        assert store.get("PROBE_DAY#2026-12-27", "TOTAL")["reserved_micro_usd"] > 0
        assert store.get("PROBE_DAY#2026-12-27", "TOTAL")["spent_micro_usd"] == 0
        assert not list(store.query("PROBE#" + VIRTUAL_DUE, "ROLLOVER_CANCEL#"))
        # Next wake is after lease expiry -> re-evaluates and lands in terminal OUTCOME_UNKNOWN.
        monkeypatch.setattr(Budget, "reserve", orig_reserve)
        next_wake = minute(run.day, 18, 18)
        assert millis(next_wake) >= crashed_night["until"]
        shared_run.move(run, next_wake)
        run = manual.current(win, clock, "owner")
        res2 = shared_run.execute(run)
        assert res2["state"] in ("DONE", "PARTIAL")
        after_night = store.get("NIGHT", VIRTUAL_DUE)
        assert after_night["owner"] != crashed_night["owner"]
        [review] = list(store.query("REVIEW", ""))
        assert review["state"] == "HELD" and review["reason"] == "OUTCOME_UNKNOWN"
        assert store.get("PROBE_DAY#2026-12-27", "TOTAL")["reserved_micro_usd"] > 0
        assert store.get("PROBE_DAY#2026-12-27", "TOTAL")["spent_micro_usd"] == 0
        assert sent == 0
    else:  # post_re_reserve_abort
        res1 = shared_run.execute(run)
        assert res1["state"] == "WAITING"
        assert store.get("NIGHT", VIRTUAL_DUE)["reason"] == "RESERVATION_DAY_CHANGED"
        crash_at = minute(run.day, 18, 18)
        shared_run.move(run, crash_at)
        run = manual.current(win, clock, "owner")
        with pytest.raises(RuntimeError, match="crash right after successor reserve"):
            shared_run.execute(run)
        assert sent == 0
        crashed_night = store.get("NIGHT", VIRTUAL_DUE)
        assert crashed_night["state"] == "RUNNING"
        assert crashed_night["until"] > millis(crash_at)
        [rec] = list(store.query("PROBE#" + VIRTUAL_DUE, "ROLLOVER_CANCEL#"))
        assert rec["consumed"] is True and rec["successor_attempt_no"] == 2
        assert store.get("PROBE_DAY#2026-12-28", "TOTAL")["reserved_micro_usd"] > 0
        assert store.get("PROBE_DAY#2026-12-28", "TOTAL")["spent_micro_usd"] == 0
        # Next wake is after lease expiry -> re-evaluates and lands in terminal OUTCOME_UNKNOWN.
        monkeypatch.setattr(Budget, "reserve", orig_reserve)
        next_wake = minute(run.day, 18, 33)
        assert millis(next_wake) >= crashed_night["until"]
        shared_run.move(run, next_wake)
        run = manual.current(win, clock, "owner")
        res2 = shared_run.execute(run)
        assert res2["state"] in ("DONE", "PARTIAL")
        after_night = store.get("NIGHT", VIRTUAL_DUE)
        assert after_night["owner"] != crashed_night["owner"]
        [review] = list(store.query("REVIEW", ""))
        assert review["state"] == "HELD" and review["reason"] == "OUTCOME_UNKNOWN"
        assert store.get("PROBE_DAY#2026-12-28", "TOTAL")["reserved_micro_usd"] > 0
        assert store.get("PROBE_DAY#2026-12-28", "TOTAL")["spent_micro_usd"] == 0
        assert sent == 0


def test_window_rollover_rejects_reacquired_or_forged_reservation(isolated, monkeypatch):
    from pjt03.daily.inbox import collect

    _, clock, win, run = _setup_window_shared(
        isolated,
        monkeypatch,
        real_at=datetime(2026, 12, 27, 23, 59, 58, tzinfo=JST),
    )
    store, sim, permit = shared_run.session(run)
    _n_papers((store, sim), monkeypatch, 1)
    send_calls = 0

    def fail_if_sent(*args, **kwargs):
        nonlocal send_calls
        send_calls += 1
        raise AssertionError("send_once must not be called")

    orig_reserve = Budget.reserve

    def strip_fresh_token(self, *args, **kwargs):
        ticket = orig_reserve(self, *args, **kwargs)
        clock.at = datetime(2026, 12, 28, 0, 0, 1, tzinfo=JST)
        # Simulate returning a re-acquired Attempt without the in-memory fresh token.
        return Attempt(ticket.pk, ticket.key, ticket.number)

    monkeypatch.setattr(models, "send_once", fail_if_sent)
    monkeypatch.setattr(Budget, "reserve", strip_fresh_token)
    with shared_io.isolated(store, sim, None):
        desk = Desk(store, sim, permit)
        event = collect(store, sim.now(), purpose="early", grant=permit.grant)[0]
        call_obj = Calls(desk, VIRTUAL_START + timedelta(days=1), night_papers=True)
        with pytest.raises(TerminalHold, match="OUTCOME_UNKNOWN"):
            call_obj(event, "select", lectures=list(range(1, 14)), topics={})
        # Reservation stays RESERVED (neither cancelled nor sent).
        run_row = store.get("PROBE#" + VIRTUAL_DUE, "RUN#" + _select_key(event.event_id))
        assert run_row["status"] == "RESERVED"
        assert store.get("PROBE_DAY#2026-12-27", "TOTAL")["reserved_micro_usd"] > 0

        # Direct call to cancel_day_rollover with forged Attempt is rejected.
        b = Budget(store, permit.limit, 12288, 4096)
        with pytest.raises(TerminalHold, match="ROUTE_DENIED"):
            b.cancel_day_rollover(
                Attempt("PROBE#" + VIRTUAL_DUE, _select_key(event.event_id), 1),
                sim.now(),
                day=VIRTUAL_START + timedelta(days=1),
                event_id=event.event_id,
                stage="select",
                request_hash=run_row["request_hash"],
                observed_real_day="2026-12-28",
            )
    assert send_calls == 0


def test_window_rollover_successor_reserve_cas_allows_only_one(isolated, monkeypatch):
    _, clock, win, run = _setup_window_shared(
        isolated,
        monkeypatch,
        real_at=datetime(2026, 12, 27, 23, 59, 58, tzinfo=JST),
    )
    store, sim, permit = shared_run.session(run)
    due = VIRTUAL_START + timedelta(days=1)
    eid = "f" * 64
    b = Budget(store, permit.limit, 12288, 4096)
    with shared_io.isolated(store, sim, None):
        t1 = b.reserve(due, sim.now(), eid, "select", "h" * 64, route=LUNA, simulated=False)
        clock.at = datetime(2026, 12, 28, 0, 0, 1, tzinfo=JST)
        assert (
            b.cancel_day_rollover(
                t1,
                sim.now(),
                day=due,
                event_id=eid,
                stage="select",
                request_hash="h" * 64,
                observed_real_day="2026-12-28",
            )
            is True
        )
        # Reusing the same ticket fails with ROUTE_DENIED.
        with pytest.raises(TerminalHold, match="ROUTE_DENIED"):
            b.cancel_day_rollover(
                t1,
                sim.now(),
                day=due,
                event_id=eid,
                stage="select",
                request_hash="h" * 64,
                observed_real_day="2026-12-28",
            )

        orig_commit = store.commit
        won = []

        def interleave_successor(*rows, **conds):
            monkeypatch.setattr(store, "commit", orig_commit)
            won.append(
                b.reserve(due, sim.now(), eid, "select", "h" * 64, route=LUNA, simulated=False)
            )
            orig_commit(*rows, **conds)

        monkeypatch.setattr(store, "commit", interleave_successor)
        with pytest.raises(Hold, match="RESERVATION_CONFLICT"):
            b.reserve(due, sim.now(), eid, "select", "h" * 64, route=LUNA, simulated=False)
    assert len(won) == 1 and won[0].number == 2
    [rec] = list(store.query("PROBE#" + VIRTUAL_DUE, "ROLLOVER_CANCEL#"))
    assert rec["consumed"] is True and rec["successor_attempt_no"] == 2


def test_window_clock_rollback_stops_without_resume(isolated, monkeypatch):
    # Case 1: rollback before send (12/27 -> 12/26) stops RUN without creating ROLLOVER_CANCEL.
    _, clock, win, run = _setup_window_shared(
        isolated,
        monkeypatch,
        real_at=datetime(2026, 12, 27, 10, 0, tzinfo=JST),
    )
    store, sim, _ = shared_run.session(run)
    calls = _n_papers((store, sim), monkeypatch, 1)
    orig_reserve = Budget.reserve

    def rollback_before_send(self, *args, **kwargs):
        ticket = orig_reserve(self, *args, **kwargs)
        clock.at = datetime(2026, 12, 26, 23, 59, 0, tzinfo=JST)
        return ticket

    monkeypatch.setattr(Budget, "reserve", rollback_before_send)
    res = shared_run.execute(run)
    assert res["state"] in ("DONE", "PARTIAL")
    [review] = list(store.query("REVIEW", ""))
    assert review["state"] == "HELD" and review["reason"] == "RESERVATION_DAY_CHANGED"
    assert not list(store.query("PROBE#" + VIRTUAL_DUE, "ROLLOVER_CANCEL#"))
    run_row = store.get("PROBE#" + VIRTUAL_DUE, "RUN#" + _select_key(review["sk"]))
    assert run_row["status"] == "STOPPED"
    assert calls == []


def test_window_clock_rollback_after_rollover_cancel_refuses_successor_reserve(
    isolated, monkeypatch
):
    # Case 2: rollback after rollover cancel (12/28 -> 12/27) refuses successor reserve.
    _, clock2, win2, run2 = _setup_window_shared(
        isolated,
        monkeypatch,
        real_at=datetime(2026, 12, 27, 23, 59, 58, tzinfo=JST),
    )
    store2, sim2, permit2 = shared_run.session(run2)
    due = VIRTUAL_START + timedelta(days=1)
    eid = "d" * 64
    b = Budget(store2, permit2.limit, 12288, 4096)
    with shared_io.isolated(store2, sim2, None):
        t1 = b.reserve(due, sim2.now(), eid, "select", "h" * 64, route=LUNA, simulated=False)
        clock2.at = datetime(2026, 12, 28, 0, 0, 1, tzinfo=JST)
        assert (
            b.cancel_day_rollover(
                t1,
                sim2.now(),
                day=due,
                event_id=eid,
                stage="select",
                request_hash="h" * 64,
                observed_real_day="2026-12-28",
            )
            is True
        )
        clock2.at = datetime(2026, 12, 27, 23, 59, 0, tzinfo=JST)
        with pytest.raises(TerminalHold, match="RESERVATION_DAY_CHANGED"):
            b.reserve(due, sim2.now(), eid, "select", "h" * 64, route=LUNA, simulated=False)


def test_window_rollover_rejects_legacy_stopped_tampered_and_out_of_scope(isolated, monkeypatch):
    _, clock, win, run = _setup_window_shared(
        isolated,
        monkeypatch,
        real_at=datetime(2026, 12, 27, 23, 59, 58, tzinfo=JST),
    )
    store, sim, permit = shared_run.session(run)
    due = VIRTUAL_START + timedelta(days=1)
    b = Budget(store, permit.limit, 12288, 4096)

    with shared_io.isolated(store, sim, None):
        # 1. Generic CANCELLED with reason RESERVATION_DAY_CHANGED leaves STOPPED -> terminal RETRY_BLOCKED.
        t_gen = b.reserve(due, sim.now(), "1" * 64, "select", "h1", route=LUNA, simulated=False)
        b.settle(t_gen, sim.now(), "CANCELLED", reason="RESERVATION_DAY_CHANGED")
        assert store.get("PROBE#" + VIRTUAL_DUE, "RUN#" + t_gen.key)["status"] == "STOPPED"
        with pytest.raises(TerminalHold, match="RETRY_BLOCKED"):
            b.reserve(due, sim.now(), "1" * 64, "select", "h1", route=LUNA, simulated=False)

        # 2. Tampered rollover record (mismatched run_id) -> terminal OUTCOME_UNKNOWN.
        t_tamper = b.reserve(due, sim.now(), "2" * 64, "select", "h2", route=LUNA, simulated=False)
        clock.at = datetime(2026, 12, 28, 0, 0, 1, tzinfo=JST)
        assert b.cancel_day_rollover(
            t_tamper,
            sim.now(),
            day=due,
            event_id="2" * 64,
            stage="select",
            request_hash="h2",
            observed_real_day="2026-12-28",
        )
        rec = store.get("PROBE#" + VIRTUAL_DUE, f"ROLLOVER_CANCEL#{t_tamper.key}#1")
        store.commit(dict(rec, run_id="0" * 32))
        with pytest.raises(TerminalHold, match="OUTCOME_UNKNOWN"):
            b.reserve(due, sim.now(), "2" * 64, "select", "h2", route=LUNA, simulated=False)

        # 3. Missing rollover record -> terminal OUTCOME_UNKNOWN.
        t_missing = b.reserve(due, sim.now(), "3" * 64, "select", "h3", route=LUNA, simulated=False)
        run_missing = store.get("PROBE#" + VIRTUAL_DUE, "RUN#" + t_missing.key)
        row_missing = store.get("PROBE#" + VIRTUAL_DUE, t_missing.sk)
        pending = store.get("PROBE_PENDING", "PENDING#" + digest(encoded(["3" * 64, "select"])))
        pending.pop("active", None)
        run_missing.update(
            status="WAITING", rollover_cancel_sk=f"ROLLOVER_CANCEL#{t_missing.key}#1"
        )
        row_missing.update(status="SETTLED", outcome="CANCELLED", actual_micro_usd=0)
        store.commit(run_missing, row_missing, pending)
        with pytest.raises(TerminalHold, match="OUTCOME_UNKNOWN"):
            b.reserve(due, sim.now(), "3" * 64, "select", "h3", route=LUNA, simulated=False)

    # 4. Non-Window shared_daily is rejected by cancel_day_rollover.
    base, base_clock, non_win_run = _setup_non_window_shared(isolated)
    nw_store, nw_sim, nw_permit = shared_run.session(non_win_run)
    nw_b = Budget(nw_store, nw_permit.limit, 12288, 4096)
    with shared_io.isolated(nw_store, nw_sim, None):
        t_nw = nw_b.reserve(
            due, nw_sim.now(), "4" * 64, "select", "h4", route=LUNA, simulated=False
        )
        with pytest.raises(TerminalHold, match="ROUTE_DENIED"):
            nw_b.cancel_day_rollover(
                t_nw,
                nw_sim.now(),
                day=due,
                event_id="4" * 64,
                stage="select",
                request_hash="h4",
                observed_real_day="2026-12-27",
            )


def test_window_rollover_new_day_budget_blocked_keeps_unknown_and_cancel_record(
    isolated, monkeypatch
):
    _, clock, win, run = _setup_window_shared(
        isolated,
        monkeypatch,
        real_at=datetime(2026, 12, 27, 23, 59, 58, tzinfo=JST),
    )
    store, sim, _ = shared_run.session(run)
    calls = _n_papers((store, sim), monkeypatch, 1)
    orig_reserve = Budget.reserve

    def roll_once(self, *args, **kwargs):
        ticket = orig_reserve(self, *args, **kwargs)
        clock.at = datetime(2026, 12, 28, 0, 0, 1, tzinfo=JST)
        return ticket

    monkeypatch.setattr(Budget, "reserve", roll_once)
    res1 = shared_run.execute(run)
    assert res1["state"] == "WAITING"
    assert store.get("NIGHT", VIRTUAL_DUE)["reason"] == "RESERVATION_DAY_CHANGED"
    monkeypatch.setattr(Budget, "reserve", orig_reserve)

    # Consume almost the entire 2026-12-28 dev cap with an UNKNOWN reservation.
    with shared_io.isolated(store, sim, None):
        dev_cap = breakdown({}, 3_500_000, day="2026-12-28")["openai"]["development_limit"]
    unknown_reserved = dev_cap - 100
    store.commit(
        dict(
            pk="PROBE_DAY#2026-12-28",
            sk="TOTAL",
            limit_micro_usd=3_500_000,
            spent_micro_usd=0,
            reserved_micro_usd=unknown_reserved,
            providers={"openai": dict(spent=0, reserved=unknown_reserved)},
            allocation={"development": {"openai": dict(spent=0, reserved=unknown_reserved)}},
        )
    )
    shared_run.move(run, minute(run.day, 18, 18))
    run = manual.current(win, clock, "owner")
    res2 = shared_run.execute(run)
    assert res2["state"] == "WAITING"
    assert store.get("NIGHT", VIRTUAL_DUE)["reason"] == "BUDGET_BLOCKED"
    assert calls == []
    t28 = store.get("PROBE_DAY#2026-12-28", "TOTAL")
    assert t28["reserved_micro_usd"] == unknown_reserved and t28["spent_micro_usd"] == 0
    [rec] = list(store.query("PROBE#" + VIRTUAL_DUE, "ROLLOVER_CANCEL#"))
    assert rec["consumed"] is False and rec.get("successor_attempt_no") is None


def test_draft_slot_key_matches_budget_reserve_across_paths(isolated, monkeypatch):
    due = VIRTUAL_START + timedelta(days=1)

    # 1. Window shared_daily -> DEV_DRAFTS
    _, _, _, win_run = _setup_window_shared(isolated, monkeypatch)
    w_store, w_sim, w_permit = shared_run.session(win_run)
    assert draft_slot_key(w_store, due) == "DEV_DRAFTS"
    with shared_io.isolated(w_store, w_sim, None):
        Budget(w_store, w_permit.limit, 8192, 16384).reserve(
            due, w_sim.now(), "a" * 64, "article", "ha", route=SOL, simulated=False
        )
    assert w_store.get("PROBE#" + VIRTUAL_DUE, "DEV_DRAFTS")["events"] == ["a" * 64]
    assert not w_store.get("PROBE#" + VIRTUAL_DUE, "DRAFTS")

    # 2. Non-Window shared_daily -> DEV_DRAFTS
    _, _, nw_run = _setup_non_window_shared(isolated)
    nw_store, nw_sim, nw_permit = shared_run.session(nw_run)
    assert draft_slot_key(nw_store, due) == "DEV_DRAFTS"
    with shared_io.isolated(nw_store, nw_sim, None):
        Budget(nw_store, nw_permit.limit, 8192, 16384).reserve(
            due, nw_sim.now(), "b" * 64, "article", "hb", route=SOL, simulated=False
        )
    assert nw_store.get("PROBE#" + VIRTUAL_DUE, "DEV_DRAFTS")["events"] == ["b" * 64]
    assert not nw_store.get("PROBE#" + VIRTUAL_DUE, "DRAFTS")

    # 3. Scheduled early -> DRAFTS
    from pjt03.operations import runtime

    base, clock = isolated
    clock.at = early.START.replace(day=26, hour=16, minute=0)
    early_due = clock.at.date() + timedelta(days=1)
    permit = runtime.active(base, clock.now())
    assert draft_slot_key(base, early_due) == "DRAFTS"
    with scheduled_editorial(base, clock.now()):
        Budget(base, permit.limit, 8192, 16384).reserve(
            early_due, clock.now(), "c" * 64, "article", "hc", route=SOL, simulated=False
        )
    assert base.get("PROBE#" + str(early_due), "DRAFTS")["events"] == ["c" * 64]
    assert not base.get("PROBE#" + str(early_due), "DEV_DRAFTS")


@pytest.mark.parametrize(
    "field_name,mutation,bad_value",
    [
        ("observed_real_day", "pop", None),
        ("observed_real_day", "set", None),
        ("observed_real_day", "set", 20261228),
        ("observed_real_day", "set", "bad-date"),
        ("reserved_cost_day", "pop", None),
        ("reserved_cost_day", "set", None),
        ("reserved_cost_day", "set", 20261227),
        ("reserved_cost_day", "set", "2026-13-40"),
    ],
)
def test_window_rollover_corrupt_cancel_record_dates_fail_closed(
    isolated, monkeypatch, field_name, mutation, bad_value
):
    _, clock, win, run = _setup_window_shared(
        isolated,
        monkeypatch,
        real_at=datetime(2026, 12, 27, 23, 59, 58, tzinfo=JST),
    )
    store, sim, permit = shared_run.session(run)
    calls = _n_papers((store, sim), monkeypatch, 1)
    orig_send = models.send_once
    sent = 0

    def tracked_send(*args, **kwargs):
        nonlocal sent
        sent += 1
        return orig_send(*args, **kwargs)

    orig_reserve = Budget.reserve

    def roll_once(self, *args, **kwargs):
        ticket = orig_reserve(self, *args, **kwargs)
        clock.at = datetime(2026, 12, 28, 0, 0, 1, tzinfo=JST)
        return ticket

    monkeypatch.setattr(models, "send_once", tracked_send)
    monkeypatch.setattr(Budget, "reserve", roll_once)
    res1 = shared_run.execute(run)
    assert res1["state"] == "WAITING"
    assert store.get("NIGHT", VIRTUAL_DUE)["reason"] == "RESERVATION_DAY_CHANGED"
    monkeypatch.setattr(Budget, "reserve", orig_reserve)

    [rec] = list(store.query("PROBE#" + VIRTUAL_DUE, "ROLLOVER_CANCEL#"))
    corrupted = dict(rec)
    if mutation == "pop":
        corrupted.pop(field_name, None)
    else:
        corrupted[field_name] = bad_value
    store.commit(corrupted)

    # Direct Budget.reserve raises TerminalHold("OUTCOME_UNKNOWN"), never KeyError/TypeError.
    with shared_io.isolated(store, sim, None):
        with pytest.raises(TerminalHold, match="OUTCOME_UNKNOWN"):
            Budget(store, permit.limit, 12288, 4096).reserve(
                VIRTUAL_START + timedelta(days=1),
                sim.now(),
                rec["event_id"],
                rec["stage"],
                rec["request_hash"],
                route=LUNA,
                simulated=False,
            )

    # Full execute path lands in terminal HELD / OUTCOME_UNKNOWN with 0 sends and no successor.
    shared_run.move(run, minute(run.day, 18, 18))
    run = manual.current(win, clock, "owner")
    res2 = shared_run.execute(run)
    assert res2["state"] in ("DONE", "PARTIAL")
    [review] = list(store.query("REVIEW", ""))
    assert review["state"] == "HELD" and review["reason"] == "OUTCOME_UNKNOWN"
    assert sent == 0 and calls == []
    assert not store.get("PROBE#" + VIRTUAL_DUE, f"TRY#{rec['key']}#2")
    rec_after = store.get("PROBE#" + VIRTUAL_DUE, rec["sk"])
    assert rec_after["consumed"] is False
    assert rec_after.get("successor_attempt_no") is None


@pytest.mark.parametrize(
    "mutation,bad_value", [("pop", None), ("set", None), ("set", 20261227), ("set", "bad-date")]
)
def test_window_pre_send_corrupt_cost_day_fails_closed(isolated, monkeypatch, mutation, bad_value):
    from pjt03.daily.inbox import collect

    _, clock, win, run = _setup_window_shared(
        isolated,
        monkeypatch,
        real_at=datetime(2026, 12, 27, 10, 0, tzinfo=JST),
    )
    store, sim, permit = shared_run.session(run)
    _n_papers((store, sim), monkeypatch, 1)
    send_calls = 0

    def fail_if_sent(*args, **kwargs):
        nonlocal send_calls
        send_calls += 1
        raise AssertionError("send_once must not be called")

    orig_reserve = Budget.reserve

    def corrupt_cost_day_after_reserve(self, *args, **kwargs):
        ticket = orig_reserve(self, *args, **kwargs)
        row = store.get(ticket.pk, ticket.sk)
        if mutation == "pop":
            row.pop("cost_day", None)
        else:
            row["cost_day"] = bad_value
        store.commit(row)
        return ticket

    monkeypatch.setattr(models, "send_once", fail_if_sent)
    monkeypatch.setattr(Budget, "reserve", corrupt_cost_day_after_reserve)
    with shared_io.isolated(store, sim, None):
        desk = Desk(store, sim, permit)
        event = collect(store, sim.now(), purpose="early", grant=permit.grant)[0]
        call_obj = Calls(desk, VIRTUAL_START + timedelta(days=1), night_papers=True)
        with pytest.raises(TerminalHold, match="OUTCOME_UNKNOWN"):
            call_obj(event, "select", lectures=list(range(1, 14)), topics={})
        run_row = store.get("PROBE#" + VIRTUAL_DUE, "RUN#" + _select_key(event.event_id))
        assert run_row["status"] == "RESERVED"
        assert store.get("PROBE_DAY#" + REAL_DAY, "TOTAL")["reserved_micro_usd"] > 0
        assert not list(store.query("PROBE#" + VIRTUAL_DUE, "ROLLOVER_CANCEL#"))
    assert send_calls == 0


@pytest.mark.parametrize("mode", ["initial", "refill", "budget", "old", "no_send"])
def test_extended_owner_supply_with_new_papers(isolated, monkeypatch, mode):
    from test_operations import call
    from test_owner_window_extension import (
        _confirm_continuity,
        _make_extension_permit,
        _migrate_five_rows,
    )
    from test_six_articles import script

    from pjt03.daily.policy import OWNER_EXTENSION_STOP
    from pjt03.operations.owner_window import authorize_owner_send, extend_session

    base, clock, win, _ = _setup_window_shared(
        isolated,
        monkeypatch,
        real_at=OWNER_STOP - timedelta(days=2),
        policy_override="2026-12-24" if mode == "old" else "2026-12-25",
    )
    ext = extend_session(win, clock, "owner", extension_permit=_make_extension_permit(win))
    _migrate_five_rows(win, ext)
    clock.at = OWNER_STOP + timedelta(hours=2)
    run = manual.current(win, clock, "owner")
    if mode != "no_send":
        authorize_owner_send(run, until=OWNER_EXTENSION_STOP)
        _confirm_continuity(run)
    store, sim, _ = shared_run.session(run)
    inputs = shared_io.Inputs(
        as_of=sim.now(),
        until=OWNER_EXTENSION_STOP,
        send_until=OWNER_EXTENSION_STOP,
        material_until=OWNER_EXTENSION_STOP,
        retention_until=OWNER_EXTENSION_STOP,
        newly_authorized=True,
        send=lambda *a: pytest.fail("unexpected transport"),
    )
    calls = _n_papers((store, sim), monkeypatch, 22 if mode == "refill" else 8)
    monkeypatch.setattr("pjt03.daily.policy.NEW_ARTICLE_FORMAT", "six")
    script(monkeypatch, calls)
    day = clock.at.date().isoformat()
    pk = "PROBE_DAY#" + day
    reserved = 0
    cap = breakdown({}, 3_500_000, day=day)["openai"]["development_limit"]
    if mode == "budget":
        select = LUNA.micros(300, 155)
        cycle = SOL.micros(300, 155) + select
        reserved = cap - 8 * select - 6 * cycle - SOL.micros(8192, 16384) + 1
        store.commit(
            dict(
                pk=pk,
                sk="TOTAL",
                limit_micro_usd=3_500_000,
                spent_micro_usd=0,
                reserved_micro_usd=reserved,
                providers={"openai": dict(spent=0, reserved=reserved)},
                allocation={"development": {"openai": dict(spent=0, reserved=reserved)}},
            )
        )
    if mode == "no_send":
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            shared_run.execute(run, inputs=inputs)
        assert not calls and not store.get(pk, "TOTAL") and not list(store.query("NEWS", ""))
        return
    res = shared_run.execute(run, inputs=inputs)
    count = {"initial": 8, "refill": 20, "budget": 6, "old": 6}[mode]
    assert calls.count("article") == calls.count("check") == count
    assert "question" not in calls
    news = call(isolated, "admin/desk")["articles"]
    assert len(news) == count and all(
        i["owner_review_until"] == OWNER_EXTENSION_STOP.isoformat() for i in news
    )
    assert len(store.get("PROBE#" + VIRTUAL_DUE, "DEV_DRAFTS")["events"]) == count
    assert not store.get("PROBE#" + VIRTUAL_DUE, "DRAFTS")
    total = store.get(pk, "TOTAL")
    assert total["reserved_micro_usd"] == reserved
    assert total["spent_micro_usd"] + reserved <= cap
    assert not base.get(pk, "TOTAL")
    if mode == "budget":
        assert (
            res["state"] == "WAITING"
            and store.get("NIGHT", VIRTUAL_DUE)["reason"] == "BUDGET_BLOCKED"
        )
    if mode == "old":
        assert not store.get("CACHE", "SPARES#" + VIRTUAL_DUE)
    if mode == "refill":
        assert len(store.get("CACHE", "SPARES#" + VIRTUAL_DUE)["entries"]) == 2
        item = news[0]
        call(
            isolated,
            "admin/decision",
            dict(
                id=item["id"],
                version=item["version"],
                action="reject",
                reason="確認",
                confirmed=True,
            ),
        )
        shared_run.move(run, minute(run.day, 18, 33))
        calls.clear()
        run = manual.current(win, clock, "owner")
        assert shared_run.execute(run, inputs=inputs)["state"] == "DONE"
        assert calls == ["article", "check"]
        latest = call(isolated, "admin/desk")["articles"]
        assert len(latest) == 20 and not any(i["id"] == item["id"] for i in latest)
        assert len(store.get("PROBE#" + VIRTUAL_DUE, "DEV_DRAFTS")["events"]) == 21
        assert len(store.get("CACHE", "SPARES#" + VIRTUAL_DUE)["entries"]) == 1
