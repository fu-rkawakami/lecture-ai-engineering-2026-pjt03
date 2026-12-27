"""Synthetic owner-ledger checks. No live feed or provider calls."""

from datetime import timedelta

import pytest
from test_early_operations import isolated as isolated
from test_operations import call
from test_operations import env as env

from pjt03.common.clock import millis
from pjt03.common.config import Hold
from pjt03.daily import early
from pjt03.daily.desk import minute
from pjt03.daily.policy import OWNER_POLICY, OWNER_STOP
from pjt03.operations import manual, runtime, shared_run
from pjt03.operations.owner_window import Window, prepare
from pjt03.reader.contract import ApiError


@pytest.fixture
def fresh(isolated, monkeypatch):
    base, clock = isolated
    clock.at = early.LAST.replace(hour=10)
    monkeypatch.setenv("OWNER_WINDOW_ID", "b" * 32)
    store = Window(base)
    data = dict(
        base.get("CONTROL", "PERMISSION")["data"],
        policy_id=OWNER_POLICY,
        expires_at=OWNER_STOP.isoformat(),
        limit_micro_usd=3500000,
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
    prepare(store, clock, "owner", permit_data=data, routes=routes, bulletins=["gcp"])
    clock.at += timedelta(seconds=1)
    shared_run.start(store, clock, "owner")
    return store, clock


def test_independent_window(isolated, fresh):
    base, clock = isolated
    store, _ = fresh
    prior = base.get("SETUP", "READY")
    assert not base.get("SETUP", "OWNER_RUN")
    assert runtime.deadline() == millis(early.STOP)
    assert not base.get("NEWS", "sample")
    clock.at = OWNER_STOP - timedelta(seconds=1)
    run = manual.current(store, clock, "owner")
    assert run.day == manual.START
    assert call(isolated, "v1/session")["manual_day"] == str(manual.START)
    assert call(isolated, "admin/desk")["articles"] == []
    assert call(isolated, "v1/news")["items"] == []
    with pytest.raises(ApiError):
        call(isolated, "v1/session", user="other")
    with pytest.raises(ApiError):
        call(isolated, "probe/news", user="probe")
    with pytest.raises(ApiError):
        shared_run.start(store, clock, "owner", replace_revision=run.marker["revision"])
    shared_run.move(run, minute(manual.START, 16))
    sim, _, permit = shared_run.session(manual.current(store, clock, "owner"))
    sim.commit(dict(pk="NEWS", sk="sample", grant="other"), active_grant=permit.grant)
    assert base.get(sim.partition("NEWS"), "sample")["expires_at"] == int(OWNER_STOP.timestamp())
    assert base.get("SETUP", "READY") == prior
    assert not base.get("NEWS", "sample")
    sim.commit(dict(pk="PROBE_DAY#2026-12-31", sk="TOTAL", spent_micro_usd=7, reserved_micro_usd=0))
    assert call(isolated, "admin/desk")["metrics"]["spent_micro_usd"] == 7
    assert call(isolated, "admin/costs")["day"] == "2026-12-31"
    clock.at = OWNER_STOP
    with pytest.raises(ApiError):
        call(isolated, "v1/session")
    with pytest.raises(Hold):
        sim.check()


def test_independent_permissions(isolated, fresh, monkeypatch):
    base, clock = isolated
    store, _ = fresh
    with pytest.raises(Hold):
        runtime.permit_for(base, store.get("CONTROL", "PERMISSION")["data"])
    with pytest.raises(Hold):
        runtime.permit_for(store, base.get("CONTROL", "PERMISSION")["data"])
    with pytest.raises(Hold):
        store.get("NEWS", "test")
    with pytest.raises(Hold):
        runtime.permit_for(
            store, dict(store.get("CONTROL", "PERMISSION")["data"], limit_micro_usd=3500001)
        )
    with pytest.raises(Hold):
        runtime.permit_for(
            store, dict(store.get("CONTROL", "PERMISSION")["data"], google_paid=True)
        )
    monkeypatch.setenv("OWNER_WINDOW_ID", "a" * 32)
    with pytest.raises(ApiError):
        call(isolated, "v1/session")
    monkeypatch.setenv("OWNER_WINDOW_ID", "*")
    with pytest.raises(Hold):
        Window(base)


def test_real_day_reservations(fresh):
    from pjt03.operations import shared_io
    from pjt03.run_control.costs import SOL, Budget, Usage

    store, clock = fresh
    clock.at = OWNER_STOP - timedelta(days=1, seconds=1)
    sim, business, permit = shared_run.session(manual.current(store, clock, "owner"))
    budget = Budget(sim, permit.limit, 8192, 16384)
    day = manual.START + timedelta(days=1)

    def reserve(k):
        return budget.reserve(
            day,
            business.now(),
            k * 64,
            "article",
            k * 64,
            route=SOL,
            simulated=False,
            repair_phase="initial",
        )

    with shared_io.isolated(sim, business, None):
        tickets = [reserve(k) for k in "abc"]
        with pytest.raises(Hold, match="BUDGET_BLOCKED"):
            reserve("d")
        assert not sim.get("PROBE_DAY#2026-12-18", "TOTAL")
        clock.at += timedelta(seconds=2)
        budget.settle(tickets[0], business.now(), "DONE", usage=Usage(300, 150, 5, 0, 0))
        reserve("d")
        prior = sim.get("PROBE_DAY#2026-12-30", "TOTAL")
        assert prior["spent_micro_usd"] == SOL.micros(300, 155)
        assert prior["reserved_micro_usd"] == SOL.micros(8192, 16384) * 2
        assert sim.get("PROBE_DAY#2026-12-31", "TOTAL")["reserved_micro_usd"] == SOL.micros(
            8192, 16384
        )


def test_one_day_owner_development_share(isolated, fresh):
    from pjt03.operations import shared_io
    from pjt03.run_control.allocations import breakdown, reserve_share

    store, clock = fresh
    run = manual.current(store, clock, "owner")
    sim, virtual, _ = shared_run.session(run)
    assert run.day == manual.START
    today = "2026-12-27"
    limit = 3_500_000
    assert breakdown({}, limit, day=today)["openai"]["development_limit"] == 700_000
    now = call(isolated, "admin/costs")
    assert now["day"] == today
    assert now["total"]["ceiling"] == limit
    assert now["allocation"]["openai"]["development_limit"] == 1_400_000
    assert now["allocation"]["google"]["development_limit"] == 0
    with shared_io.isolated(sim, virtual, None):
        total = dict(limit_micro_usd=limit)
        reserve_share(total, "openai", 1_400_000, development=True, day=today)
        with pytest.raises(Hold, match="BUDGET_BLOCKED"):
            reserve_share(total, "openai", 1, development=True, day=today)
        assert breakdown({}, limit, day="2026-12-26")["openai"]["development_limit"] == 700_000
        assert breakdown({}, limit, day="2026-12-28")["openai"]["development_limit"] == 700_000
        assert breakdown({}, limit, day=None)["openai"]["development_limit"] == 600_000
        clock.at = early.STOP
        assert breakdown({}, limit, day=today)["openai"]["development_limit"] == 700_000
    after = call(isolated, "admin/costs")
    assert after["day"] == "2026-12-28"
    assert after["allocation"]["openai"]["development_limit"] == 700_000
