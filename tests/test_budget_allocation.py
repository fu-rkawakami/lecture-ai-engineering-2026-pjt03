"""The live daily ceiling remains shared. Development cannot exhaust it."""

import pytest
from test_early_operations import isolated as isolated
from test_operations import call
from test_operations import env as env

from pjt03.common.config import Hold
from pjt03.run_control.costs import Budget, Usage


def test_development_limit_does_not_block_daily_work(isolated):
    store, clock = isolated
    b = Budget(store, 4_000_000, 8192, 16384)

    def reserve(key, dev):
        return b.reserve(
            clock.at.date(),
            clock.at,
            key,
            "article",
            key,
            simulated=False,
            budget_purpose="dev" if dev else "daily",
        )

    t = reserve("test", True)
    b.settle(t, clock.at, "UNKNOWN")
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        reserve("test2", True)
    daily = reserve("regular", False)
    b.settle(daily, clock.at, "DONE", usage=Usage(1000, 100, 100, 0, 0))
    summary = call(isolated, "admin/costs")
    google = summary["allocation"]["google"]
    assert google["development"] == dict(reserved=135168, spent=0)
    assert google["daily"] == dict(reserved=0, spent=3000)
    assert google["development_available"] == 64832
    assert google["daily_available"] == 861832
    assert summary["total"]["reserved"] == 135168
    clock.advance(86400)
    assert call(isolated, "admin/costs")["allocation"]["google"]["development_available"] == 200000
    assert reserve("test2", True)


def test_cancellation_and_aggregate_guard(isolated):
    store, clock = isolated
    b = Budget(store, 4_000_000, 8192, 16384)

    def reserve(n, dev):
        return b.reserve(
            clock.at.date(),
            clock.at,
            str(n),
            "question",
            "request",
            simulated=False,
            budget_purpose="dev" if dev else "daily",
        )

    t = reserve(1, True)
    b.settle(t, clock.at, "CANCELLED")
    t = reserve(2, True)
    b.settle(t, clock.at, "DONE", usage=Usage(8192, 1500, 4000, 0, 0))
    assert call(isolated, "admin/costs")["allocation"]["google"]["development"]["spent"] == 53538
    for i in range(7):
        reserve(3 + i, False)
    for dev in (True, False):
        with pytest.raises(Hold, match="BUDGET_BLOCKED"):
            reserve(10, dev)


def test_legacy_usage_is_not_relabelled(isolated):
    store, clock = isolated
    store.commit(
        dict(
            pk="PROBE_DAY#" + clock.at.date().isoformat(),
            sk="TOTAL",
            providers={"google": dict(reserved=100000, spent=0)},
            limit_micro_usd=4000000,
            reserved_micro_usd=100000,
            spent_micro_usd=0,
        )
    )
    b = Budget(store, 4_000_000, 8192, 16384)
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        b.reserve(
            clock.at.date(), clock.at, "a", "article", "x", simulated=False, budget_purpose="dev"
        )
    b.reserve(
        clock.at.date(), clock.at, "b", "article", "y", simulated=False, budget_purpose="daily"
    )
    g = call(isolated, "admin/costs")["allocation"]["google"]
    assert g["unallocated"]["reserved"] == 100000
    assert g["daily"]["reserved"] == 135168
    assert g["development_available"] == 100000


def test_development_overrun_and_slots_are_isolated(isolated):
    store, clock = isolated
    budget = Budget(store, 4000000, 8192, 8192)
    day = clock.at.date()
    t = budget.reserve(
        day, clock.at, "example", "article", "r", simulated=False, budget_purpose="dev"
    )
    budget.settle(t, clock.at, "CHARGED_FAILURE", usage=Usage(8192, 9000, 0, 0, 0))
    assert store.get("PROBE_STOP", "dev_google")["stopped"]
    assert not store.get("PROBE_STOP", "google").get("stopped")
    with pytest.raises(Hold, match="ROUTE_BLOCKED"):
        budget.reserve(day, clock.at, "new", "article", "r", simulated=False, budget_purpose="dev")
    budget.reserve(day, clock.at, "live", "article", "r", simulated=False, budget_purpose="daily")
    assert store.get("PROBE#" + day.isoformat(), "DRAFTS")["events"] == ["live"]


def test_dated_google_development_grant_does_not_borrow_daily_capacity(isolated):
    store, clock = isolated
    day = clock.at.date()
    budget = Budget(store, 4_000_000, 8192, 16384)

    def reserve(name):
        return budget.reserve(
            day, clock.at, name, "article", name, simulated=False, budget_purpose="dev"
        )

    budget.settle(reserve("first"), clock.at, "UNKNOWN")
    row = store.get("PROBE_DAY#" + day.isoformat(), "TOTAL")
    row["google_dev_grant"] = dict(day=day.isoformat(), extra_micro_usd=250000)
    store.commit(row)
    for k in ("a", "b"):
        budget.settle(reserve(k), clock.at, "UNKNOWN")
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        reserve("beyond")
    summary = call(isolated, "admin/costs")
    assert summary["providers"]["google"]["ceiling"] == 1250000
    assert summary["providers"]["openai"]["ceiling"] == 3000000
    assert summary["total"]["ceiling"] == 4000000
    allocation = summary["allocation"]["google"]
    assert allocation["development_limit"] == 450000
    assert allocation["development_available"] == 450000 - 3 * 135168
    assert allocation["daily_available"] >= 800000
    clock.advance(86400)
    other = call(isolated, "admin/costs")
    assert other["providers"]["google"]["ceiling"] == 1000000
    assert other["allocation"]["google"]["development_limit"] == 200000


@pytest.mark.parametrize(
    "day,extra", [("2026-12-23", 250000), ("2026-12-22", 250001), ("2026-12-22", True)]
)
def test_invalid_grant_cannot_raise_limit(day, extra):
    from pjt03.run_control.allocations import breakdown

    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        breakdown(
            dict(
                pk="PROBE_DAY#2026-12-22",
                sk="TOTAL",
                google_dev_grant=dict(day=day, extra_micro_usd=extra),
            ),
            4000000,
        )


def test_google_replay_grant_supplement_bounds():
    from pjt03.run_control.allocations import breakdown, supplement

    assert supplement({}) == (0, ())
    eid = "a" * 64
    total = dict(
        pk="PROBE_DAY#2026-12-22",
        sk="TOTAL",
        google_replay_grant=dict(
            day="2026-12-22", edition="2026-12-23", events=[eid], extra_micro_usd=750_000
        ),
    )
    assert supplement(total) == (750_000, [eid])
    assert breakdown(total, 4_000_000) == breakdown(
        dict(pk="PROBE_DAY#2026-12-22", sk="TOTAL"), 4_000_000
    )
    for bad in (
        dict(total, pk="PROBE_DAY#2026-12-23"),
        dict(
            total, google_replay_grant=dict(total["google_replay_grant"], extra_micro_usd=750_001)
        ),
        dict(total, google_replay_grant=dict(total["google_replay_grant"], events=["bad"])),
    ):
        with pytest.raises(Hold, match="BUDGET_BLOCKED"):
            supplement(bad)
