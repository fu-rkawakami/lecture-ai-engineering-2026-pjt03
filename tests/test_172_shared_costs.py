"""Acceptance tests for Issue #172: shared daily costs, stops, and reservations."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
from unittest.mock import Mock

import pytest
from manual_case import current, inputs
from test_discovery_search import response as search_response
from test_early_operations import isolated as isolated
from test_operations import env as env
from test_operations import start
from test_window_shared_supply import (
    VIRTUAL_DUE,
    _n_papers,
    _setup_window_shared,
    sending,
)

from pjt03.adapters import models
from pjt03.adapters.dynamo import Store, pack
from pjt03.common.clock import JST, FixtureClock, millis
from pjt03.common.config import Hold, OperationsLedger
from pjt03.common.rehearsal import rehearsal
from pjt03.daily.calls import Calls, Pause
from pjt03.daily.desk import Desk, minute
from pjt03.daily.inbox import collect
from pjt03.daily.recovery import resolve
from pjt03.discovery.search import ROUTE as SEARCH_ROUTE
from pjt03.discovery.search import TOOL_MICROS, Search, SearchPolicy
from pjt03.operations import console, discovery, shared_io, shared_run
from pjt03.run_control.allocations import breakdown, limit_date
from pjt03.run_control.costs import (
    HELIUM,
    LUNA,
    SOL,
    Budget,
    TerminalHold,
    Usage,
    draft_slot_key,
    owner_window_supply,
    started_draft_events,
)
from pjt03.run_control.model_policy import Decision
from pjt03.run_control.policy import LEASE_MS

EVIDENCE = "e" * 64


def _make_search(store, clock, day, *, budget_purpose=None, limit=3_000_000):
    policy = SearchPolicy(
        max_inputs=10000, until=millis(clock.now() + timedelta(days=2)), bounds_verified=True
    )
    setup = store.get("SETUP", "READY")
    if not setup:
        setup = dict(
            pk="SETUP",
            sk="READY",
            purpose=store.settings.purpose,
            grant="g",
            limit=limit,
            until=policy.until,
        )
    setup = dict(setup, limit=limit, until=policy.until, web_search=policy.fingerprint)
    if store.settings.purpose == "early":
        discovery.configure(
            setup,
            dict(
                routes=["web_search"],
                metadata=True,
                search_bounds_verified=True,
                policy_id="test",
                min_interval_s=300,
                until=policy.until,
            ),
        )
        setup["web_search"] = policy.fingerprint
    store.commit(setup)
    return Search(
        store,
        clock,
        day,
        setup["grant"],
        limit,
        Mock(return_value="private-key"),
        policy=policy,
        send=Mock(return_value=search_response()),
        budget_purpose=budget_purpose,
    )


# ---------------------------------------------------------------------------
# 1. Explicit budget_purpose required; zero key-prefix / sort-key inference
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_purpose", [None, "", "unknown", "early", "rehearsal", True, 123])
def test_budget_reserve_rejects_missing_or_invalid_purpose(isolated, bad_purpose):
    store, clock = isolated
    day = clock.at.date()
    budget = Budget(store, 4_000_000, 8192, 16384)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        budget.reserve(
            day,
            clock.at,
            "a" * 64,
            "article",
            "h" * 64,
            simulated=False,
            budget_purpose=bad_purpose,
        )
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        draft_slot_key(store, day, purpose=bad_purpose)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        started_draft_events(store, day, purpose=bad_purpose)


def test_budget_reserve_enforces_store_purpose_consistency(isolated, monkeypatch):
    base, clock = isolated
    due = date(2026, 12, 20)
    daily_store = Store(base.client, OperationsLedger("daily"))
    # Plain daily/early stores cannot claim manual purpose.
    for store in (base, daily_store):
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            Budget(store, 3_000_000, 8192, 16384).reserve(
                due, clock.at, "a" * 64, "article", "h", simulated=False, budget_purpose="manual"
            )
    # Manual Scoped store cannot claim daily purpose.
    _, _, _, run = _setup_window_shared(isolated, monkeypatch)
    w_store, sim, permit = shared_run.session(run)
    with sending(w_store, sim):
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            Budget(w_store, permit.limit, 8192, 16384).reserve(
                date.fromisoformat(VIRTUAL_DUE),
                sim.now(),
                "a" * 64,
                "article",
                "h",
                route=SOL,
                simulated=False,
                budget_purpose="daily",
            )


def test_simulated_reserve_still_works_without_budget_purpose(make_run):
    store = make_run(purpose="dev").store
    now = datetime(2026, 12, 1, 18, tzinfo=JST)
    ticket = Budget(store, 10_000, 1000, 200).reserve(
        date(2026, 12, 2), now, "sim-1", "select", "h1"
    )
    assert ticket.number == 1


def test_search_requires_purpose_and_never_infers_from_sort_key(env):
    daily, clock = env
    clock.at = datetime(2027, 2, 7, 18, tzinfo=JST)
    day = date(2027, 2, 8)
    s_none = _make_search(daily, clock, day, budget_purpose=None)
    for bad in (None, "", "manual", "other", 1):
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            s_none._reserve("TRY#WEB#ja", "q", budget_purpose=bad)

    # Sort key TRY#WEB#DIAGNOSTIC#* with explicit budget_purpose="daily" is treated as daily!
    wire_over = search_response()
    wire_over.body["output"][:0] = [wire_over.body["output"][0]] * 25
    s_daily = replace(s_none, budget_purpose="daily", send=Mock(return_value=wire_over))
    with pytest.raises(Hold, match="COST_OVERRUN"):
        s_daily._request("TRY#WEB#DIAGNOSTIC#ONE", "diagnostic")
    diag_row = daily.get("PROBE#" + day.isoformat(), "TRY#WEB#DIAGNOSTIC#ONE")
    assert diag_row["budget_purpose"] == "daily"
    assert diag_row["development"] is False
    assert daily.get("PROBE_STOP", "web_search")["stopped"] is True
    assert not daily.get("PROBE_STOP", "dev_web_search").get("stopped")
    total = daily.get("PROBE_DAY#2027-02-07", "TOTAL")
    assert total["allocation"]["daily"]["openai"]["spent"] > 0
    assert "development" not in total["allocation"]

    # Sort key TRY#WEB#ja with explicit budget_purpose="dev" is treated as dev!
    s_dev = replace(s_none, budget_purpose="dev", send=Mock(return_value=wire_over))
    with pytest.raises(Hold, match="COST_OVERRUN"):
        s_dev._request("TRY#WEB#ja", "ja query")
    ja_row = daily.get("PROBE#" + day.isoformat(), "TRY#WEB#ja")
    assert ja_row["budget_purpose"] == "dev"
    assert ja_row["development"] is True
    assert daily.get("PROBE_STOP", "dev_web_search")["stopped"] is True
    total2 = daily.get("PROBE_DAY#2027-02-07", "TOTAL")
    assert total2["allocation"]["development"]["openai"]["spent"] > 0


# ---------------------------------------------------------------------------
# 2. Shared PROBE_DAY#, manual vs dev separation, manual exception isolation
# ---------------------------------------------------------------------------


def test_shared_probe_day_and_manual_dev_separation(isolated, monkeypatch):
    base, clock, win, run = _setup_window_shared(
        isolated, monkeypatch, real_at=datetime(2027, 1, 10, 12, tzinfo=JST)
    )
    real_day = "2027-01-10"
    daily = Store(base.client, OperationsLedger("daily"))
    w_store, sim, permit = shared_run.session(run)
    due = date.fromisoformat(VIRTUAL_DUE)

    # All three stores point to the exact same unprefixed PROBE_DAY#<real_day>.
    assert daily.partition("PROBE_DAY#" + real_day) == "PROBE_DAY#" + real_day
    assert base.partition("PROBE_DAY#" + real_day) == "PROBE_DAY#" + real_day
    assert w_store.partition("PROBE_DAY#" + real_day) == "PROBE_DAY#" + real_day

    # 1. Manual run reserves > 20% (> 700,000) via 4 article calls (4 * 180,224 = 720,896).
    b_manual = Budget(w_store, permit.limit, 8192, 16384)
    with sending(w_store, sim):
        for i in range(4):
            t = b_manual.reserve(
                due,
                sim.now(),
                f"{i}" * 64,
                "article",
                f"h{i}",
                route=SOL,
                simulated=False,
                budget_purpose="manual",
                repair_phase="initial",
            )
            row = w_store.get(t.pk, t.sk)
            assert row["budget_purpose"] == "manual"
            assert row["development"] is False
            b_manual.settle(t, sim.now(), "DONE", usage=Usage(1000, 100, 0, 0, 0))

    total = daily.get("PROBE_DAY#" + real_day, "TOTAL")
    manual_spent = 4 * SOL.micros(1000, 100)
    assert total["spent_micro_usd"] == manual_spent
    assert total["allocation"]["manual"]["openai"] == dict(spent=manual_spent, reserved=0)
    assert "development" not in total["allocation"]

    # Breakdown keeps dev limit at 20% (700,000) and dev actuals at 0!
    shares = breakdown(total, 3_500_000, day=real_day)["openai"]
    assert shares["manual"] == dict(spent=manual_spent, reserved=0)
    assert shares["development"] == dict(spent=0, reserved=0)
    assert shares["development_limit"] == 700_000
    assert shares["development_available"] == 700_000
    assert shares["manual_available"] == 3_500_000 - manual_spent
    assert shares["daily_available"] == 3_500_000 - manual_spent

    # 2. A dev reservation on the SAME manual Scoped store still enforces 20% dev cap and 6-draft cap!
    b_dev = Budget(w_store, permit.limit, 1000, 69800)  # 700,000 on SOL
    with sending(w_store, sim), owner_window_supply(w_store, due, phase="initial"):
        t_dev = b_dev.reserve(
            due,
            sim.now(),
            "d" * 64,
            "question",
            "hd1",
            route=SOL,
            simulated=False,
            budget_purpose="dev",
        )
        assert w_store.get(t_dev.pk, t_dev.sk)["budget_purpose"] == "dev"
        assert w_store.get(t_dev.pk, t_dev.sk)["development"] is True
        # Second dev reservation exceeds 20% cap -> BUDGET_BLOCKED even inside manual transport!
        with pytest.raises(Hold, match="BUDGET_BLOCKED"):
            b_dev.reserve(
                due,
                sim.now(),
                "e" * 64,
                "question",
                "hd2",
                route=SOL,
                simulated=False,
                budget_purpose="dev",
            )
        b_dev.settle(t_dev, sim.now(), "CANCELLED")

        # Dev articles are ALWAYS capped at 6 even inside owner_window_supply!
        b_dev_art = Budget(w_store, permit.limit, 100, 100)
        for i in range(6):
            t = b_dev_art.reserve(
                due,
                sim.now(),
                f"a{i:063d}",
                "article",
                f"da{i}",
                route=SOL,
                simulated=False,
                budget_purpose="dev",
            )
            b_dev_art.settle(t, sim.now(), "CANCELLED")
        with pytest.raises(Hold, match="DRAFT_LIMIT"):
            b_dev_art.reserve(
                due,
                sim.now(),
                "b" * 64,
                "article",
                "da7",
                route=SOL,
                simulated=False,
                budget_purpose="dev",
            )

    # 3. Daily reservation on OperationsLedger("daily") shares the EXACT same PROBE_DAY# row and CAS.
    b_daily = Budget(daily, permit.limit, 1000, 1000)
    t_daily = b_daily.reserve(
        date(2027, 1, 11),
        clock.at,
        "f" * 64,
        "select",
        "hf",
        simulated=False,
        budget_purpose="daily",
    )
    shared_total = w_store.get("PROBE_DAY#" + real_day, "TOTAL")
    assert shared_total["allocation"]["daily"]["openai"]["reserved"] == LUNA.micros(1000, 1000)
    assert shared_total["allocation"]["manual"]["openai"]["spent"] == manual_spent
    b_daily.settle(t_daily, clock.at, "CANCELLED")


def test_manual_stop_scope_unified_to_provider_while_dev_stop_still_blocks(isolated, monkeypatch):
    _, clock, _, run = _setup_window_shared(
        isolated, monkeypatch, real_at=datetime(2027, 1, 10, 12, tzinfo=JST)
    )
    w_store, sim, permit = shared_run.session(run)
    due = date.fromisoformat(VIRTUAL_DUE)
    b = Budget(w_store, permit.limit, 1000, 100)
    with sending(w_store, sim):
        t = b.reserve(
            due,
            sim.now(),
            "1" * 64,
            "select",
            "h1",
            route=LUNA,
            simulated=False,
            budget_purpose="manual",
        )
        # Cost overrun on manual writes to PROBE_STOP/openai, NOT dev_openai.
        b.settle(t, sim.now(), "CHARGED_FAILURE", usage=Usage(1000, 200, 0, 0, 0))
    assert w_store.get("PROBE_STOP", "openai")["stopped"] is True
    assert w_store.get("PROBE_STOP", "openai")["reason"] == "COST_OVERRUN"
    assert not w_store.get("PROBE_STOP", "dev_openai")

    # Clear openai stop; a pre-existing dev_openai stop still safely blocks manual!
    row = w_store.get("PROBE_STOP", "openai")
    w_store.commit(dict(row, stopped=False, reason=""))
    w_store.commit(dict(pk="PROBE_STOP", sk="dev_openai", stopped=True, reason="COST_OVERRUN"))
    with sending(w_store, sim):
        with pytest.raises(Hold, match="ROUTE_BLOCKED"):
            b.reserve(
                due,
                sim.now(),
                "2" * 64,
                "select",
                "h2",
                route=LUNA,
                simulated=False,
                budget_purpose="manual",
            )


def test_pre_172_dev_drafts_do_not_revive_slots_on_manual_resume(isolated, monkeypatch):
    _, _, _, run = _setup_window_shared(isolated, monkeypatch, policy_override="2026-12-24")
    w_store, sim, permit = shared_run.session(run)
    due = date.fromisoformat(VIRTUAL_DUE)
    # Seed 6 pre-#172 manual drafts in legacy DEV_DRAFTS.
    legacy_ids = [f"{i}" * 64 for i in range(6)]
    w_store.commit(dict(pk="PROBE#" + VIRTUAL_DUE, sk="DEV_DRAFTS", events=legacy_ids))
    assert started_draft_events(w_store, due, purpose="manual") == set(legacy_ids)
    b = Budget(w_store, permit.limit, 8192, 16384)
    with sending(w_store, sim):
        # 7th event hits DRAFT_LIMIT (legacy DEV_DRAFTS slots were NOT reset by MANUAL_DRAFTS!).
        with pytest.raises(Hold, match="DRAFT_LIMIT"):
            b.reserve(
                due,
                sim.now(),
                "9" * 64,
                "article",
                "h9",
                route=SOL,
                simulated=False,
                budget_purpose="manual",
                repair_phase="initial",
            )


# ---------------------------------------------------------------------------
# 3. Business day vs real JST day, limit_date, rollover & regression
# ---------------------------------------------------------------------------


def test_limit_date_does_not_override_explicit_day_under_rehearsal(isolated, monkeypatch):
    _, _, _, run = _setup_window_shared(
        isolated, monkeypatch, real_at=datetime(2027, 1, 10, 12, tzinfo=JST)
    )
    w_store, sim, _ = shared_run.session(run)
    with shared_io.isolated(w_store, sim, None):
        assert limit_date("2027-01-15") == date(2027, 1, 15)
        assert breakdown({}, 3_500_000, day="2027-01-15")["openai"]["development_limit"] == 600_000
        assert breakdown({}, 3_500_000, day="2027-01-10")["openai"]["development_limit"] == 700_000


def test_console_dashboard_passes_real_cost_day_to_budget_status(env):
    store, clock = env
    start(env)
    # Business clock is 2027-01-14 (temporary cap 3.5M); server_clock is 2027-01-15 (standard cap 3M).
    clock.at = datetime(2027, 1, 14, 18, tzinfo=JST)
    server_clock = FixtureClock(datetime(2027, 1, 15, 1, tzinfo=JST))
    store.commit(
        dict(
            pk="PROBE_DAY#2027-01-15",
            sk="TOTAL",
            limit_micro_usd=1_000_000,
            spent_micro_usd=1_000_001,
            reserved_micro_usd=0,
            providers={"openai": dict(spent=1_000_001, reserved=0)},
        )
    )
    board = console.dashboard(store, clock, server_clock=server_clock)
    assert board["metrics"]["spent_micro_usd"] == 1_000_001
    assert board["metrics"]["budget_status"] == "EXCEEDED"


def test_daily_pre_send_rollover_and_clock_regression(isolated, monkeypatch):
    base, clock = isolated
    clock.at = datetime(2026, 12, 26, 16, 0, 0, tzinfo=JST)
    calls_mock = _n_papers((base, clock), monkeypatch, 1)
    from pjt03.operations import runtime

    permit = runtime.active(base, clock.now())
    desk = Desk(base, clock, permit)
    due = date(2026, 12, 27)
    event = collect(base, clock.now(), purpose="early", grant=permit.grant)[0]
    clock.at = datetime(2026, 12, 26, 23, 59, 58, tzinfo=JST)

    # Case A: forward rollover D1 -> D2 cancels on D1 and raises Pause (no send).
    orig_reserve = Budget.reserve
    sent = []
    monkeypatch.setattr(models, "send_once", lambda *a, **k: sent.append(a))

    def roll_forward(self, *args, **kwargs):
        t = orig_reserve(self, *args, **kwargs)
        clock.at = datetime(2026, 12, 27, 0, 0, 1, tzinfo=JST)
        return t

    monkeypatch.setattr(Budget, "reserve", roll_forward)
    c = Calls(desk, due, night_papers=True)
    with pytest.raises(Pause, match="RESERVATION_DAY_CHANGED"):
        c(event, "select", lectures=list(range(1, 14)), topics={})
    assert sent == [] and calls_mock == []
    t26 = base.get("PROBE_DAY#2026-12-26", "TOTAL")
    assert t26["reserved_micro_usd"] == 0 and t26["spent_micro_usd"] == 0
    assert not base.get("PROBE_DAY#2026-12-27", "TOTAL")

    # Case B: real-clock regression D1 -> D0 raises TerminalHold("RESERVATION_DAY_CHANGED") (no send).
    clock.at = datetime(2026, 12, 27, 1, 0, 0, tzinfo=JST)
    event2 = replace(event, event_id="b" * 64)

    def roll_back(self, *args, **kwargs):
        t = orig_reserve(self, *args, **kwargs)
        clock.at = datetime(2026, 12, 26, 23, 59, 0, tzinfo=JST)
        return t

    monkeypatch.setattr(Budget, "reserve", roll_back)
    monkeypatch.setattr(c, "validate", lambda *a, **k: None)
    with pytest.raises(TerminalHold, match="RESERVATION_DAY_CHANGED"):
        c(event2, "select", lectures=list(range(1, 14)), topics={})
    assert sent == []
    t27 = base.get("PROBE_DAY#2026-12-27", "TOTAL")
    assert t27["reserved_micro_usd"] == 0 and t27["spent_micro_usd"] == 0


# ---------------------------------------------------------------------------
# 4. Legacy reservation compatibility & legacy DAILY#PROBE_DAY# fail-closed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("legacy_mode", ["dev_flag", "unallocated"])
def test_legacy_reservations_settle_without_reviving_budget(isolated, legacy_mode):
    store, clock = isolated
    day = date(2026, 12, 20)
    cost_day = clock.at.date().isoformat()
    b = Budget(store, 4_000_000, 8192, 16384)
    # Create a real reservation, then strip budget_purpose (and development for unallocated) to mimic pre-#172 rows.
    t = b.reserve(
        day,
        clock.at,
        "a" * 64,
        "article",
        "h1",
        simulated=False,
        budget_purpose="dev" if legacy_mode == "dev_flag" else "daily",
    )
    row = store.get(t.pk, t.sk)
    row.pop("budget_purpose")
    if legacy_mode == "unallocated":
        row.pop("development")
        total = store.get("PROBE_DAY#" + cost_day, "TOTAL")
        total.pop("allocation", None)
        store.commit(row, total)
        # Unallocated reservation still reduces dev_available and does not inflate room!
        shares = breakdown(store.get("PROBE_DAY#" + cost_day, "TOTAL"), 4_000_000, day=cost_day)[
            "google"
        ]
        assert shares["unallocated"]["reserved"] == row["reserved_micro_usd"]
        assert shares["development_available"] == 200_000 - row["reserved_micro_usd"]
    else:
        store.commit(row)
    # Settle via Budget.settle works cleanly without re-inference!
    actual = b.settle(t, clock.at, "DONE", usage=Usage(1000, 100, 0, 0, 0))
    assert actual == HELIUM.micros(1000, 100)
    settled_total = store.get("PROBE_DAY#" + cost_day, "TOTAL")
    assert settled_total["reserved_micro_usd"] == 0
    assert settled_total["spent_micro_usd"] == actual


def test_legacy_daily_probe_day_fails_closed(env):
    store, clock = env
    start(env)
    cost_day = clock.now().astimezone(JST).date().isoformat()
    # Seed pre-#172 DAILY#PROBE_DAY#<cost_day>/TOTAL directly in DynamoDB.
    store.client.put_item(
        TableName=store.table,
        Item=pack(
            dict(
                pk="DAILY#PROBE_DAY#" + cost_day,
                sk="TOTAL",
                limit_micro_usd=1_000_000,
                spent_micro_usd=500_000,
                reserved_micro_usd=0,
                revision=1,
            )
        ),
    )
    # 1. Budget.reserve fails closed with BUDGET_BLOCKED.
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        Budget(store, 1_000_000, 1000, 1000).reserve(
            date(2027, 2, 8),
            clock.now(),
            "a" * 64,
            "select",
            "h1",
            simulated=False,
            budget_purpose="daily",
        )
    # 2. Search._reserve fails closed with BUDGET_BLOCKED.
    search = _make_search(store, clock, date(2027, 2, 8), budget_purpose="daily", limit=1_000_000)
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        search._reserve("TRY#WEB#ja", "q")
    # 3. console.dashboard reports UNKNOWN; console.api_costs marks incomplete=True.
    assert console.dashboard(store, clock)["metrics"]["budget_status"] == "UNKNOWN"
    costs = console.api_costs(store, clock)
    assert costs["incomplete"] is True and costs["allocation"] is None


# ---------------------------------------------------------------------------
# 5. Audit fixes: High #1, High #2, High #3, Low #10-2
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("retry_header_kind", ["seconds", "http_date"])
def test_audit_high1_retry_after_uses_real_clock_for_manual_and_editor(
    isolated, monkeypatch, retry_header_kind
):
    from scripts import manual_editor

    real_start = datetime(2027, 1, 10, 12, 0, 0, tzinfo=JST)
    base, clock, win, run = _setup_window_shared(isolated, monkeypatch, real_at=real_start)
    store, sim, permit = shared_run.session(run)
    # Virtual business day is 2026-12-18 (23 days behind real clock!).
    assert sim.now().date() == date(2026, 12, 18)
    real_decode = models.decode_reply
    _n_papers((store, sim), monkeypatch, 1)
    monkeypatch.setattr(models, "decode_reply", real_decode)

    if retry_header_kind == "seconds":
        header = "3600"  # +60 min from real 12:00 -> real 13:00 JST
        expected_retry_ms = millis(datetime(2027, 1, 10, 13, 0, 0, tzinfo=JST))
    else:
        # HTTP-date: +5 min in real time (03:05 GMT == 12:05 JST -> next 15m tick 12:15 JST)
        header = (
            (real_start + timedelta(minutes=5))
            .astimezone(UTC)
            .strftime("%a, %d %b %Y %H:%M:%S GMT")
        )
        expected_retry_ms = millis(datetime(2027, 1, 10, 12, 15, 0, tzinfo=JST))

    monkeypatch.setattr(
        models,
        "send_once",
        lambda *a, **k: models.WireReply(429, {}, "rate_limit_exceeded", header),
    )
    res = shared_run.execute(run, inputs=inputs(run))
    assert res["state"] == "WAITING"
    stop = store.get("PROBE_STOP", "openai")
    assert stop["retry_at"] == expected_retry_ms
    assert not store.get("PROBE_STOP", "dev_openai")

    # Advancing ONLY virtual business clock by +2 hours MUST NOT bypass the cooldown!
    shared_run.move(run, minute(run.day, 20, 3))
    run = current(isolated)
    store, sim, _ = shared_run.session(run)
    assert shared_run.execute(run, inputs=inputs(run))["state"] == "WAITING"
    with pytest.raises(Hold, match="RETRY_BLOCKED"):
        store.check_openai_stops(sim.now())

    # manual_editor.invoke also refuses during real-clock cooldown even after virtual clock moved!
    client = Mock()
    aws = Mock(client=Mock(return_value=client))
    with pytest.raises(Hold, match="RETRY_BLOCKED"):
        manual_editor.invoke(
            aws, run, send_until=clock.now() + timedelta(hours=1), code_sha256="sha"
        )
    client.invoke.assert_not_called()

    # Advance REAL clock past expected_retry_ms while virtual clock stays on 2026-12-27 -> UNBLOCKED!
    clock.at = datetime.fromtimestamp(expected_retry_ms / 1000 + 1, JST)
    store.check_openai_stops(sim.now())
    # And manual_editor passes stop check (reaches lambda config check).
    client.get_function_configuration.return_value = dict(
        CodeSha256="sha",
        Handler="bootstrap.editor",
        State="Active",
        LastUpdateStatus="Successful",
        Environment=dict(Variables=dict(PURPOSE="early")),
    )
    client.invoke.return_value = dict(StatusCode=200, Payload=BytesIO(b'{"state":"DONE"}'))
    assert manual_editor.invoke(
        aws, run, send_until=clock.now() + timedelta(hours=1), code_sha256="sha"
    ) == {"state": "DONE"}


def test_audit_high2_manual_resolve_lease_uses_real_clock(isolated, monkeypatch):
    real_start = datetime(2027, 1, 10, 12, 0, 0, tzinfo=JST)
    _, clock, _, run = _setup_window_shared(isolated, monkeypatch, real_at=real_start)
    store, sim, permit = shared_run.session(run)
    due = date.fromisoformat(VIRTUAL_DUE)
    b = Budget(store, permit.limit, 8192, 16384)
    with sending(store, sim):
        ticket = b.reserve(
            due,
            sim.now(),
            "a" * 64,
            "article",
            "h1",
            route=SOL,
            simulated=False,
            budget_purpose="manual",
            repair_phase="initial",
        )
        b.settle(ticket, sim.now(), "UNKNOWN", reason="TIMEOUT")
    attempt = store.get(ticket.pk, ticket.sk)
    assert attempt["reserved_at"] == millis(real_start)

    # Moving ONLY virtual clock by +30 min MUST still fail LEASE_MS check with UNSAFE_WINDOW!
    shared_run.move(run, sim.now() + timedelta(minutes=30))
    run = current(isolated)
    store, sim, _ = shared_run.session(run)
    receipt = dict(
        action="no_charge",
        day=VIRTUAL_DUE,
        attempt=ticket.sk,
        revision=attempt["revision"],
        evidence=EVIDENCE,
    )
    with shared_io.isolated(store, sim, None):
        with pytest.raises(Hold, match="UNSAFE_WINDOW"):
            resolve(store, sim.now(), receipt)

    # Advancing REAL clock by LEASE_MS (without moving virtual clock further) succeeds!
    clock.advance(LEASE_MS / 1000)
    with shared_io.isolated(store, sim, None):
        out = resolve(store, sim.now(), receipt)
    assert out["state"] == "RESOLVED"
    assert store.get("PROBE_DAY#2027-01-10", "TOTAL")["reserved_micro_usd"] == 0


@pytest.mark.parametrize("action", ["no_charge", "charged"])
@pytest.mark.parametrize("purpose", ["daily", "dev"])
def test_audit_high3_web_search_manual_recovery(env, action, purpose):
    daily, clock = env
    clock.at = datetime(2027, 2, 7, 18, tzinfo=JST)
    day = date(2027, 2, 8)
    search = _make_search(daily, clock, day, budget_purpose=purpose, limit=3_000_000)
    sk = "TRY#WEB#ja" if purpose == "daily" else "TRY#WEB#DIAGNOSTIC#1"
    row, _ = search._reserve(sk, "q")
    reserved = row["reserved_micro_usd"]
    # Mark UNKNOWN (simulating timeout).
    search._settle(row, Decision("UNKNOWN", "OUTCOME_UNKNOWN"))
    unknown_row = daily.get("PROBE#" + day.isoformat(), sk)
    assert unknown_row["status"] == "UNKNOWN"

    receipt = dict(
        action=action,
        day=day.isoformat(),
        attempt=sk,
        revision=unknown_row["revision"],
        evidence=EVIDENCE,
    )
    if action == "charged":
        receipt["usage"] = dict(inputs=2000, visible=500, thinking=0, cache_read=0, cache_write=0)
        receipt["search_actions"] = 3

    # Before LEASE_MS -> UNSAFE_WINDOW.
    with pytest.raises(Hold, match="UNSAFE_WINDOW"):
        resolve(daily, clock.now(), receipt)

    # After LEASE_MS -> resolves, updates PROBE_DAY + allocation, records RESOLUTION.
    clock.advance(LEASE_MS / 1000)
    out = resolve(daily, clock.now(), receipt)
    assert out["state"] == "RESOLVED"
    assert daily.get("RESOLUTION", out["reference"])["attempt"] == sk

    settled = daily.get("PROBE#" + day.isoformat(), sk)
    total = daily.get("PROBE_DAY#2027-02-07", "TOTAL")
    pool = "development" if purpose == "dev" else "daily"
    if action == "no_charge":
        assert settled["outcome"] == "CANCELLED"
        assert settled["actual_micro_usd"] == 0
        assert total["reserved_micro_usd"] == 0 and total["spent_micro_usd"] == 0
        assert total["allocation"][pool]["openai"] == dict(reserved=0, spent=0)
    else:
        expected = SEARCH_ROUTE.micros(2000, 500) + 3 * TOOL_MICROS
        assert expected < reserved
        assert settled["outcome"] == "CHARGED_FAILURE"
        assert settled["actual_micro_usd"] == expected
        assert settled["search_actions"] == 3
        assert total["reserved_micro_usd"] == 0 and total["spent_micro_usd"] == expected
        assert total["allocation"][pool]["openai"] == dict(reserved=0, spent=expected)


def test_audit_low10_2_resolve_invalid_inputs_always_raise_invalid_receipt(env):
    daily, clock = env
    clock.at = datetime(2027, 2, 7, 18, tzinfo=JST)
    _make_search(daily, clock, date(2027, 2, 8), budget_purpose="daily", limit=3_000_000)
    base_receipt = dict(
        action="charged",
        day="2027-02-08",
        attempt="TRY#" + "a" * 64 + "#1",
        revision=1,
        evidence=EVIDENCE,
        usage=dict(inputs=100, visible=10, thinking=0, cache_read=0, cache_write=0),
    )
    bad_cases = [
        dict(base_receipt, day=None),
        dict(base_receipt, day=20270208),
        dict(base_receipt, day="not-a-date"),
        dict(base_receipt, day="2027-02-30"),
        dict(base_receipt, attempt=123),
        dict(base_receipt, usage=None),
        dict(base_receipt, usage="bad"),
        dict(base_receipt, usage=[]),
        dict(base_receipt, usage={}),
        dict(base_receipt, usage=dict(inputs=100)),
        dict(base_receipt, usage=dict(base_receipt["usage"], extra=1)),
        dict(base_receipt, usage=dict(base_receipt["usage"], inputs=-1)),
        dict(base_receipt, usage=dict(base_receipt["usage"], inputs=True)),
        dict(
            base_receipt,
            usage=dict(inputs=0, visible=0, thinking=0, cache_read=0, cache_write=0),
        ),
        # search_actions is rejected on non-web attempts
        dict(base_receipt, search_actions=1),
        # invalid search_actions on web attempt
        dict(base_receipt, attempt="TRY#WEB#ja", search_actions=-1),
        dict(base_receipt, attempt="TRY#WEB#ja", search_actions=True),
        dict(base_receipt, attempt="TRY#WEB#ja", search_actions="2"),
    ]
    for bad in bad_cases:
        with pytest.raises(Hold, match="INVALID_RECEIPT"):
            resolve(daily, clock.now(), bad)


def test_web_search_recovery_overrun_and_legacy_unallocated_settlement(env):
    daily, clock = env
    clock.at = datetime(2027, 2, 7, 18, tzinfo=JST)
    day = date(2027, 2, 8)
    search = _make_search(daily, clock, day, budget_purpose="dev", limit=3_000_000)

    # 1. Overrun during recovery.resolve stops dev_web_search (not web_search).
    row, _ = search._reserve("TRY#WEB#DIAGNOSTIC#OVERRUN", "q")
    search._settle(row, Decision("UNKNOWN", "OUTCOME_UNKNOWN"))
    u_row = daily.get("PROBE#" + day.isoformat(), "TRY#WEB#DIAGNOSTIC#OVERRUN")
    clock.advance(LEASE_MS / 1000)
    resolve(
        daily,
        clock.now(),
        dict(
            action="charged",
            day=day.isoformat(),
            attempt="TRY#WEB#DIAGNOSTIC#OVERRUN",
            revision=u_row["revision"],
            evidence=EVIDENCE,
            usage=dict(inputs=1000, visible=100, thinking=0, cache_read=0, cache_write=0),
            search_actions=u_row["action_cap"] + 1,
        ),
    )
    assert daily.get("PROBE_STOP", "dev_web_search")["stopped"] is True
    assert not daily.get("PROBE_STOP", "web_search").get("stopped")

    # 2. Legacy unallocated TRY#WEB#ja (missing budget_purpose and development) settles cleanly.
    s_daily = replace(search, budget_purpose="daily")
    row2, _ = s_daily._reserve("TRY#WEB#ja", "q")
    row2_saved = daily.get("PROBE#" + day.isoformat(), "TRY#WEB#ja")
    row2_saved.pop("budget_purpose")
    row2_saved.pop("development")
    total = daily.get("PROBE_DAY#2027-02-07", "TOTAL")
    total["allocation"].pop("daily", None)
    daily.commit(row2_saved, total)
    clock.advance(LEASE_MS / 1000)
    out = resolve(
        daily,
        clock.now(),
        dict(
            action="no_charge",
            day=day.isoformat(),
            attempt="TRY#WEB#ja",
            revision=row2_saved["revision"],
            evidence=EVIDENCE,
        ),
    )
    assert out["state"] == "RESOLVED"
    assert daily.get("PROBE_DAY#2027-02-07", "TOTAL")["reserved_micro_usd"] == 0


def test_shared_probe_day_cas_between_daily_and_manual(isolated, monkeypatch):
    base, clock, _, run = _setup_window_shared(
        isolated, monkeypatch, real_at=datetime(2027, 1, 10, 12, tzinfo=JST)
    )
    daily = Store(base.client, OperationsLedger("daily"))
    w_store, sim, permit = shared_run.session(run)
    b_manual = Budget(w_store, permit.limit, 1000, 1000)
    b_daily = Budget(daily, permit.limit, 1000, 1000)
    orig_commit = w_store.commit

    def interleave_daily(*rows, **conds):
        monkeypatch.setattr(w_store, "commit", orig_commit)
        token = rehearsal.set(None)
        try:
            b_daily.reserve(
                date(2027, 1, 11),
                clock.at,
                "d" * 64,
                "select",
                "hd",
                simulated=False,
                budget_purpose="daily",
            )
        finally:
            rehearsal.reset(token)
        orig_commit(*rows, **conds)

    with sending(w_store, sim):
        monkeypatch.setattr(w_store, "commit", interleave_daily)
        with pytest.raises(Hold, match="RESERVATION_CONFLICT"):
            b_manual.reserve(
                date.fromisoformat(VIRTUAL_DUE),
                sim.now(),
                "m" * 64,
                "select",
                "hm",
                route=LUNA,
                simulated=False,
                budget_purpose="manual",
            )
    total = daily.get("PROBE_DAY#2027-01-10", "TOTAL")
    assert total["reserved_micro_usd"] == LUNA.micros(1000, 1000)
    assert total["allocation"]["daily"]["openai"]["reserved"] == LUNA.micros(1000, 1000)
    assert "manual" not in total["allocation"]
