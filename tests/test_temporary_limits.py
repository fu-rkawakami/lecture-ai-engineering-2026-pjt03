"""Real reservation paths with a local ledger and no provider requests."""

from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from manual_case import begin
from test_early_operations import _eight_papers
from test_early_operations import isolated as isolated
from test_operations import call, wake
from test_operations import env as env

from pjt03.common.clock import JST, millis
from pjt03.common.config import Hold
from pjt03.daily import early
from pjt03.discovery.search import Search, SearchPolicy
from pjt03.operations import discovery, shared_io, shared_run
from pjt03.operations.budget_status import daily_budget_status
from pjt03.run_control.costs import (
    HELIUM,
    LUNA,
    SOL,
    Budget,
    Usage,
    editorial_route,
    openai_editorial,
    scheduled_editorial,
)


def test_jst_boundary_and_settlement(isolated):
    store, clock = isolated
    budget = Budget(store, 4_000_000, 8192, 16384)

    def reserve(at):
        return budget.reserve(
            early.LAST.date(),
            at,
            at.isoformat(),
            "article",
            "request",
            simulated=False,
            budget_purpose="daily",
        )

    start = datetime(2026, 12, 25, 15, tzinfo=UTC)
    end = datetime(2027, 1, 14, 15, tzinfo=UTC)
    ticket = reserve(start - timedelta(seconds=1))
    with scheduled_editorial(store, start):
        assert budget.settle(ticket, start, "DONE", usage=Usage(1000, 100, 100, 0, 0)) == 3000
    assert store.get("PROBE_DAY#2026-12-25", "TOTAL")["spent_micro_usd"] == 3000
    for at in (start, end - timedelta(seconds=1)):
        with pytest.raises(Hold, match="BUDGET_BLOCKED"):
            reserve(at)
        assert not store.get("PROBE_DAY#" + at.astimezone(JST).date().isoformat(), "TOTAL")
    assert reserve(end)


def test_temporary_cap_including_prior_usage_and_search(isolated):
    store, clock = isolated
    clock.at = early.START.replace(day=26, hour=16)
    setup = store.get("SETUP", "READY")
    discovery.configure(
        setup,
        dict(
            routes=["web_search"],
            metadata=True,
            search_bounds_verified=True,
            policy_id="test",
            min_interval_s=300,
            until=millis(early.STOP),
        ),
    )
    store.commit(setup)
    summary = call(isolated, "admin/costs")
    assert summary["providers"]["openai"]["ceiling"] == 3_500_000
    assert summary["providers"]["google"]["ceiling"] == 0
    assert summary["total"]["ceiling"] == 3_500_000
    assert summary["allocation"]["openai"]["development_available"] == 700000
    assert call(isolated, "admin/desk")["control"]["limit_micro_usd"] == 3_500_000
    amount = 3_100_000
    store.commit(
        dict(
            pk="PROBE_DAY#2026-12-26",
            sk="TOTAL",
            limit_micro_usd=4_000_000,
            providers={
                "openai": dict(spent=amount, reserved=0),
                "google": dict(spent=100000, reserved=0),
            },
            spent_micro_usd=amount + 100000,
            reserved_micro_usd=0,
        )
    )
    search = Search(
        store,
        clock,
        early.LAST.date(),
        setup["grant"],
        4_000_000,
        Mock(),
        SearchPolicy(131072, setup["until"], True),
        send=Mock(),
        budget_purpose="daily",
    )
    row, _ = search._reserve("TRY#WEB#ja", "fixture")
    assert row["reserved_micro_usd"] > 250000
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        search("en")
    assert not search.key.called and not search.send.called
    view = call(isolated, "admin/costs")
    assert view["providers"]["google"]["today"] == 100000
    assert view["allocation"]["openai"]["daily_available"] == 300000 - row["reserved_micro_usd"]
    assert call(isolated, "admin/desk")["metrics"]["budget_status"] == "OK"
    assert store.get("PROBE_DAY#2026-12-26", "TOTAL")["limit_micro_usd"] == 4_000_000


def test_development_share_and_regular_work(isolated):
    store, clock = isolated
    clock.at = early.START.replace(day=26, hour=18)
    day = clock.at.date()
    budget = Budget(store, 4_000_000, 1000, 69800)

    def reserve(event, development):
        return budget.reserve(
            day,
            clock.at,
            event,
            "check",
            "request",
            simulated=False,
            budget_purpose="dev" if development else "daily",
        )

    ticket = reserve("one", True)
    assert store.get(ticket.pk, ticket.sk)["reserved_micro_usd"] == 700000
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        reserve("next", True)
    assert reserve("scheduled", False)
    assert call(isolated, "admin/costs")["allocation"]["openai"]["development_available"] == 0


def test_scheduled_generation_uses_openai(isolated, monkeypatch):
    store, clock = isolated
    clock.at = early.START.replace(day=26, hour=16)
    calls = _eight_papers(isolated, monkeypatch)
    assert wake(isolated) == "DONE"
    assert calls.count("article") == calls.count("question") == 5
    assert "google" not in store.get("PROBE_DAY#2026-12-26", "TOTAL")["providers"]
    attempts = list(store.query("PROBE#2026-12-27", "TRY#"))
    assert {row["stage"] for row in attempts} == {"select", "article", "check", "question"}
    for row in attempts:
        expected = SOL if row["stage"] in ("article", "question") else LUNA
        assert row["route"] == asdict(expected)
        assert row["editorial_trial"] and not row["development"]
    assert not openai_editorial()


def test_frozen_manual_day_uses_real_date_for_caps(isolated, monkeypatch):
    _, clock = isolated
    clock.at = early.START.replace(day=26, hour=16)
    run = begin(isolated, monkeypatch, day=early.FIRST_RUN.date())
    summary = call(isolated, "admin/costs")
    assert summary["day"] == "2026-12-26"
    assert summary["total"]["ceiling"] == 3_500_000
    assert summary["providers"]["google"]["ceiling"] == 0
    assert summary["allocation"]["openai"]["manual_available"] == 3_500_000
    assert summary["allocation"]["openai"]["development_limit"] == 700_000
    store, simulated, _ = shared_run.session(run)
    with shared_io.isolated(store, simulated, None):
        row = dict(
            spent_micro_usd=100_000,
            reserved_micro_usd=0,
            providers={"google": dict(spent=100_000, reserved=0)},
        )
        assert daily_budget_status(4_000_000, row, day=summary["day"]) == "OK"


def test_scheduled_routes_expire_and_old_charge_can_still_settle(isolated):
    store, _ = isolated
    budget = Budget(store, 4_000_000, 8192, 16384)
    end = datetime(2027, 1, 14, 15, tzinfo=UTC)
    before = end - timedelta(seconds=1)
    day = end.astimezone(JST).date()
    with scheduled_editorial(store, before):
        assert editorial_route("select") == editorial_route("check") == LUNA
        assert editorial_route("article") == editorial_route("question") == SOL
        assert editorial_route("article", repair_phase="repair") == LUNA
        assert editorial_route("article", repair_phase="targeted") == LUNA
        assert editorial_route("article", rewrite_version=1) == LUNA
        assert editorial_route("article", correction_version=1) == LUNA
        with pytest.raises(Hold, match="RESERVATION_DAY_CHANGED"):
            budget.reserve(
                day,
                end,
                "midnight",
                "article",
                "expired",
                route=SOL,
                simulated=False,
                budget_purpose="daily",
            )
        for route in (LUNA, HELIUM):
            with pytest.raises(Hold, match="ROUTE_DENIED"):
                budget.reserve(
                    day,
                    before,
                    "invalid",
                    "article",
                    "denied",
                    route=route,
                    simulated=False,
                    budget_purpose="daily",
                )
        ticket = budget.reserve(
            day,
            before,
            "draft",
            "article",
            "request",
            route=SOL,
            simulated=False,
            budget_purpose="daily",
        )
    assert not openai_editorial()
    with scheduled_editorial(store, end):
        assert editorial_route("check") == SOL
        assert editorial_route("question") == editorial_route("article") == HELIUM
        usage = Usage(1000, 100, 100, 0, 0)
        assert budget.settle(ticket, end, "DONE", usage=usage) == SOL.micros(1000, 200)
        assert store.get("PROBE_DAY#2027-01-14", "TOTAL")["reserved_micro_usd"] == 0
        assert not store.get("PROBE_DAY#2027-01-15", "TOTAL")
    with pytest.raises(RuntimeError), scheduled_editorial(store, before):
        assert openai_editorial()
        raise RuntimeError
    assert not openai_editorial()
