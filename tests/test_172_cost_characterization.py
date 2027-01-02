"""Characterization and regression tests pinning #172 cost, allocation, and status behavior.

Covers normal, error, and boundary behaviors across:
1. ``pjt03.run_control.allocations`` (2027-01-15 00:00 JST switch, explicit ``daily``/``manual``/``dev``
   shares, unresolved reservation deduction, grants, real-day limit_date without rehearsal override)
2. ``pjt03.run_control.costs`` (reserve/settle/cancel/unknown lifecycle, provider/total/dev caps,
   PROBE_STOP states, real vs simulated/virtual day keys, explicit ``draft_slot_key`` & shared
   ``PROBE_DAY#`` storage keys, duplicate/re-execution/recheck guards)
3. ``pjt03.operations.budget_status`` and ``pjt03.operations.console.api_costs`` (warning levels,
   monthly/daily aggregation, manual vs scheduled, incomplete provider attribution)

Runs entirely on in-memory moto/fake stores (no DynamoDB Local on port 8000).
"""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from manual_case import begin, inputs
from moto import mock_aws
from test_early_operations import isolated as isolated
from test_operations import env as env

from pjt03.adapters.dynamo import Store
from pjt03.adapters.dynamo import test_client as fixture_client
from pjt03.common.clock import JST, FixtureClock, millis
from pjt03.common.config import DailyLedger, Hold, PilotLedger
from pjt03.common.rehearsal import rehearsal
from pjt03.operations import shared_io, shared_run
from pjt03.operations.budget_status import daily_budget_status, provider_ceilings
from pjt03.operations.console import api_costs
from pjt03.reader.contract import ApiError
from pjt03.run_control.allocations import (
    breakdown,
    effective_limit,
    extend_share,
    limit_date,
    provider_limit,
    reserve_share,
    settle_share,
    temporary_limits,
)
from pjt03.run_control.costs import (
    HELIUM,
    LUNA,
    MAX_DRAFT_EVENTS,
    SOL,
    SUPPLY_EDITION,
    Budget,
    Usage,
    draft_slot_key,
    scheduled_editorial,
)

BEFORE_CUTOVER = datetime(2027, 1, 14, 23, 59, 59, tzinfo=JST)
AT_CUTOVER = datetime(2027, 1, 15, 0, 0, 0, tzinfo=JST)
USAGE_SMALL = Usage(inputs=100, visible=50, thinking=50, cache_read=0, cache_write=0)


def _total_row(
    day: str,
    *,
    limit: int = 4_000_000,
    spent: int = 0,
    reserved: int = 0,
    openai: tuple[int, int] | None = None,
    google: tuple[int, int] | None = None,
    providers: dict | None = None,
    allocation: dict | None = None,
    **extra,
) -> dict:
    if providers is None:
        providers = {}
        if openai is not None:
            providers["openai"] = dict(spent=openai[0], reserved=openai[1])
        if google is not None:
            providers["google"] = dict(spent=google[0], reserved=google[1])
    row = dict(
        pk="PROBE_DAY#" + day,
        sk="TOTAL",
        limit_micro_usd=limit,
        spent_micro_usd=spent,
        reserved_micro_usd=reserved,
        providers=providers,
        **extra,
    )
    if allocation is not None:
        row["allocation"] = allocation
    return row


def _fake_rehearsal(real_at: datetime) -> SimpleNamespace:
    return SimpleNamespace(store=SimpleNamespace(run=SimpleNamespace(clock=FixtureClock(real_at))))


# ---------------------------------------------------------------------------
# 1. src/pjt03/run_control/allocations.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("at", "expected_day", "is_temp", "limit", "eff", "openai_cap", "google_cap"),
    [
        # 2027-01-14 23:59:59 JST (== 2027-01-14T14:59:59Z): temporary limits still active
        (BEFORE_CUTOVER, "2027-01-14", True, 4_000_000, 3_500_000, 3_500_000, 0),
        (
            datetime(2027, 1, 14, 14, 59, 59, tzinfo=UTC),
            "2027-01-14",
            True,
            4_000_000,
            3_500_000,
            3_500_000,
            0,
        ),
        (BEFORE_CUTOVER, "2027-01-14", True, 3_500_000, 3_500_000, 3_500_000, 0),
        (BEFORE_CUTOVER, "2027-01-14", True, 2_500_000, 2_500_000, 2_500_000, 0),
        # 2027-01-15 00:00:00 JST (== 2027-01-14T15:00:00Z): standard limits restored
        (AT_CUTOVER, "2027-01-15", False, 4_000_000, 4_000_000, 3_000_000, 1_000_000),
        (
            datetime(2027, 1, 14, 15, 0, 0, tzinfo=UTC),
            "2027-01-15",
            False,
            4_000_000,
            4_000_000,
            3_000_000,
            1_000_000,
        ),
        (AT_CUTOVER, "2027-01-15", False, 3_500_000, 3_500_000, 3_000_000, 1_000_000),
        (AT_CUTOVER, "2027-01-15", False, 2_500_000, 2_500_000, 2_500_000, 1_000_000),
        (AT_CUTOVER, "2027-01-15", False, 500_000, 500_000, 500_000, 500_000),
    ],
)
def test_jst_cutover_2027_01_15_effective_limit_and_provider_ceilings(
    at, expected_day, is_temp, limit, eff, openai_cap, google_cap
):
    day = at.astimezone(JST).date().isoformat()
    assert day == expected_day
    assert temporary_limits(day) is is_temp
    assert effective_limit(limit, day=day) == eff
    assert provider_ceilings(limit, {}, day=day) == {"openai": openai_cap, "google": google_cap}
    assert provider_limit({}, "openai", day=day) == (3_500_000 if is_temp else 3_000_000)
    assert provider_limit({}, "google", day=day) == (0 if is_temp else 1_000_000)


def test_limit_date_validation_and_rehearsal_clock_override():
    assert limit_date(None) is None
    assert temporary_limits(None) is False
    assert effective_limit(4_000_000, day=None) == 4_000_000

    for bad in ("", "2027-1-15", "2027-01-32", "20270115", 20270115, date(2027, 1, 15)):
        with pytest.raises(Hold, match="BUDGET_BLOCKED"):
            limit_date(bad)  # type: ignore[arg-type]

    # Post-#172: limit_date honors the passed real cost day directly without rehearsal override.
    token = rehearsal.set(_fake_rehearsal(AT_CUTOVER))
    try:
        assert limit_date(None) is None
        assert limit_date("2027-01-14") == date(2027, 1, 14)
        assert temporary_limits("2027-01-14") is True
        assert effective_limit(4_000_000, day="2027-01-14") == 3_500_000
        assert provider_limit({}, "google", day="2027-01-14") == 0
    finally:
        rehearsal.reset(token)

    token = rehearsal.set(_fake_rehearsal(BEFORE_CUTOVER))
    try:
        assert limit_date("2027-01-15") == date(2027, 1, 15)
        assert temporary_limits("2027-01-15") is False
        assert effective_limit(4_000_000, day="2027-01-15") == 4_000_000
        assert provider_limit({}, "google", day="2027-01-15") == 1_000_000
    finally:
        rehearsal.reset(token)


def test_provider_limit_google_dev_grant_temporary_window_vs_standard():
    # During temporary window google base is 0, so google_dev_grant does not unlock google spend.
    temp_total = _total_row(
        "2027-01-14",
        google_dev_grant=dict(day="2027-01-14", extra_micro_usd=250_000),
    )
    assert provider_limit(temp_total, "google", day="2027-01-14") == 0
    assert provider_ceilings(4_000_000, temp_total, day="2027-01-14") == {
        "openai": 3_500_000,
        "google": 0,
    }

    # On 2027-01-15 google base is 1_000_000, so a valid grant raises cap up to 1_250_000.
    post_total = _total_row(
        "2027-01-15",
        google_dev_grant=dict(day="2027-01-15", extra_micro_usd=250_000),
    )
    assert provider_limit(post_total, "google", day="2027-01-15") == 1_250_000
    assert provider_ceilings(4_000_000, post_total, day="2027-01-15") == {
        "openai": 3_000_000,
        "google": 1_250_000,
    }
    assert provider_ceilings(1_100_000, post_total, day="2027-01-15")["google"] == 1_100_000

    # Invalid grant boundaries on a day with non-zero google base must fail closed.
    for bad_total in (
        _total_row("2027-01-15", google_dev_grant=dict(day="2027-01-15", extra_micro_usd=0)),
        _total_row("2027-01-15", google_dev_grant=dict(day="2027-01-15", extra_micro_usd=250_001)),
        _total_row("2027-01-15", google_dev_grant=dict(day="2027-01-14", extra_micro_usd=1)),
        _total_row("2027-01-15", google_dev_grant="not-a-dict"),
        dict(
            _total_row("2027-01-15", google_dev_grant=dict(day="2027-01-15", extra_micro_usd=1)),
            sk="OTHER",
        ),
    ):
        with pytest.raises(Hold, match="BUDGET_BLOCKED"):
            provider_limit(bad_total, "google", day="2027-01-15")


def test_breakdown_manual_vs_scheduled_20_percent_and_reserved_deduction():
    # Post-#172: development always stays capped at 20%, while manual draws from shared daily/provider room.
    b_14_sched = breakdown({}, 4_000_000, day="2027-01-14", manual=False)
    b_14_manual = breakdown({}, 4_000_000, day="2027-01-14", manual=True)
    assert b_14_sched["openai"]["development_limit"] == 700_000
    assert b_14_sched["openai"]["development_available"] == 700_000
    assert b_14_sched["openai"]["daily_available"] == 3_500_000
    assert b_14_sched["google"]["development_limit"] == 0
    assert b_14_manual["openai"]["development_limit"] == 700_000
    assert b_14_manual["openai"]["manual_available"] == 3_500_000
    assert b_14_manual["google"]["development_limit"] == 0
    assert b_14_manual["google"]["manual_available"] == 0

    b_15_sched = breakdown({}, 4_000_000, day="2027-01-15", manual=False)
    b_15_manual = breakdown({}, 4_000_000, day="2027-01-15", manual=True)
    assert b_15_sched["openai"]["development_limit"] == 600_000
    assert b_15_sched["google"]["development_limit"] == 200_000
    assert b_15_manual["openai"]["development_limit"] == 600_000
    assert b_15_manual["google"]["development_limit"] == 200_000
    assert b_15_manual["openai"]["manual_available"] == 3_000_000
    assert b_15_manual["google"]["manual_available"] == 1_000_000

    # Cross-provider aggregate dev_room binding when limit=3_000_000 (dev_limit=600_000):
    # OpenAI holds 500_000 unsettled development reservation -> only 100_000 dev_room remains
    # for Google under purpose="dev", whereas verified purpose="manual" has Google's full 1_000_000 cap.
    row = _total_row(
        "2027-01-15",
        limit=3_000_000,
        reserved=500_000,
        openai=(0, 500_000),
        allocation={"development": {"openai": dict(spent=0, reserved=500_000)}},
    )
    sched = breakdown(row, 3_000_000, day="2027-01-15", manual=False)
    man = breakdown(row, 3_000_000, day="2027-01-15", manual=True)
    assert sched["openai"]["development_available"] == 100_000
    assert sched["google"]["development_available"] == 100_000
    assert sched["google"]["daily_available"] == 1_000_000
    assert man["openai"]["development_available"] == 100_000
    assert man["openai"]["manual_available"] == 2_500_000
    assert man["google"]["manual_available"] == 1_000_000

    # Exact micro-USD boundary in reserve_share for purpose="dev" vs verified purpose="manual".
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        reserve_share(dict(row), "google", 100_001, purpose="dev", day="2027-01-15")
    row_sched = _total_row(
        "2027-01-15",
        limit=3_000_000,
        reserved=500_000,
        openai=(0, 500_000),
        allocation={"development": {"openai": dict(spent=0, reserved=500_000)}},
    )
    reserve_share(row_sched, "google", 100_000, purpose="dev", day="2027-01-15")
    assert row_sched["allocation"]["development"]["google"]["reserved"] == 100_000

    row_man = _total_row(
        "2027-01-15",
        limit=3_000_000,
        reserved=500_000,
        openai=(0, 500_000),
        allocation={"development": {"openai": dict(spent=0, reserved=500_000)}},
    )
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        reserve_share(row_man, "google", 1, purpose="manual", day="2027-01-15")
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        reserve_share(
            row_man, "google", 1_000_001, purpose="manual", day="2027-01-15", verified_manual=True
        )
    reserve_share(
        row_man, "google", 1_000_000, purpose="manual", day="2027-01-15", verified_manual=True
    )
    assert row_man["allocation"]["manual"]["google"]["reserved"] == 1_000_000

    # Unallocated (legacy) reservations reduce both provider headroom and global dev_room across
    # providers (dev_limit=800_000 minus 750_000 unallocated openai -> google dev_available=50_000).
    legacy_row = _total_row(
        "2027-01-15",
        limit=4_000_000,
        spent=500_000,
        reserved=250_000,
        openai=(500_000, 250_000),
    )
    legacy_bd = breakdown(legacy_row, 4_000_000, day="2027-01-15", manual=False)
    assert legacy_bd["openai"]["unallocated"] == dict(spent=500_000, reserved=250_000)
    assert legacy_bd["openai"]["development_available"] == 0
    assert legacy_bd["google"]["development_available"] == 50_000
    assert legacy_bd["google"]["daily_available"] == 1_000_000

    # Negative unallocated (allocation exceeds provider total) fails closed.
    corrupt = _total_row(
        "2027-01-15",
        spent=100,
        openai=(100, 0),
        allocation={"daily": {"openai": dict(spent=101, reserved=0)}},
    )
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        breakdown(corrupt, 4_000_000, day="2027-01-15")


def test_extend_share_and_settle_share_boundaries():
    total = _total_row("2027-01-15", limit=4_000_000)
    reserve_share(total, "openai", 10_000, purpose="dev", day="2027-01-15")
    extend_share(total, "openai", 5_000, purpose="dev")
    assert total["allocation"]["development"]["openai"] == dict(spent=0, reserved=15_000)

    # Legacy row without "development" or "budget_purpose" key is a no-op.
    settle_share(total, {"reserved_micro_usd": 999_999}, "openai", 123)
    assert total["allocation"]["development"]["openai"] == dict(spent=0, reserved=15_000)

    # Settling more reserved than held fails closed.
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        settle_share(total, {"budget_purpose": "dev", "reserved_micro_usd": 15_001}, "openai", 0)

    # Exact settlement with overrun actual > reserved still releases reserved and adds actual.
    settle_share(total, {"budget_purpose": "dev", "reserved_micro_usd": 15_000}, "openai", 18_000)
    assert total["allocation"]["development"]["openai"] == dict(spent=18_000, reserved=0)


# ---------------------------------------------------------------------------
# 2. src/pjt03/run_control/costs.py
# ---------------------------------------------------------------------------


def test_reserve_settle_done_cancel_and_unknown_slot_deduction_and_resend(isolated):
    store, _ = isolated
    at = AT_CUTOVER + timedelta(hours=10)
    day = at.date()
    cost_day = day.isoformat()
    # select (openai gpt-6-luna): 1000*100 + 200*500 = 200_000 nano = 200 micro-USD
    amount = LUNA.micros(1000, 200)
    assert amount == 200
    budget = Budget(store, 400, 1000, 200)

    # 1) Normal reserve -> settle(DONE)
    t_done = budget.reserve(
        day, at, "ev-done", "select", "h1", simulated=False, budget_purpose="daily"
    )
    total = store.get("PROBE_DAY#" + cost_day, "TOTAL")
    assert total["reserved_micro_usd"] == 200
    assert total["spent_micro_usd"] == 0
    assert total["providers"]["openai"] == dict(reserved=200, spent=0)
    assert total["allocation"]["daily"]["openai"] == dict(reserved=200, spent=0)

    actual = budget.settle(t_done, at, "DONE", usage=USAGE_SMALL)
    assert actual == LUNA.micros(100, 100) == 60
    total = store.get("PROBE_DAY#" + cost_day, "TOTAL")
    assert total["reserved_micro_usd"] == 0
    assert total["spent_micro_usd"] == 60
    assert total["allocation"]["daily"]["openai"] == dict(reserved=0, spent=60)
    assert store.get(t_done.pk, "RUN#" + t_done.key)["status"] == "SETTLED"

    # 2) Normal reserve -> pre-send cancel (CANCELLED) restores capacity & prevents same-key resend
    t_cancel = budget.reserve(
        day, at, "ev-cancel", "select", "h2", simulated=False, budget_purpose="daily"
    )
    with pytest.raises(Hold, match="INVALID_OUTCOME"):
        budget.settle(t_cancel, at, "CANCELLED", usage=USAGE_SMALL)
    assert budget.settle(t_cancel, at, "CANCELLED") == 0
    total = store.get("PROBE_DAY#" + cost_day, "TOTAL")
    assert total["reserved_micro_usd"] == 0
    assert total["spent_micro_usd"] == 60
    assert store.get(t_cancel.pk, "RUN#" + t_cancel.key)["status"] == "STOPPED"
    with pytest.raises(Hold, match="RETRY_BLOCKED"):
        budget.reserve(
            day, at, "ev-cancel", "select", "h2", simulated=False, budget_purpose="daily"
        )

    # 3) UNKNOWN keeps reservation deducted & blocks resend with same OR different request_hash
    # Remaining budget is 400 - 60 = 340 -> one 200 reservation fits, second 200 cannot.
    t_unk = budget.reserve(
        day, at, "ev-unk", "select", "h3", simulated=False, budget_purpose="daily"
    )
    with pytest.raises(Hold, match="INVALID_OUTCOME"):
        budget.settle(t_unk, at, "UNKNOWN", usage=USAGE_SMALL)
    with pytest.raises(Hold, match="INVALID_OUTCOME"):
        budget.settle(t_unk, at, "UNKNOWN", stop_route=True)
    assert budget.settle(t_unk, at, "UNKNOWN", reason="TIMEOUT") is None

    total = store.get("PROBE_DAY#" + cost_day, "TOTAL")
    assert total["reserved_micro_usd"] == 200
    assert total["spent_micro_usd"] == 60
    assert store.get(t_unk.pk, "RUN#" + t_unk.key)["status"] == "UNKNOWN"
    for req_hash in ("h3", "h3-modified"):
        with pytest.raises(Hold, match="OUTCOME_UNKNOWN"):
            budget.reserve(
                day, at, "ev-unk", "select", req_hash, simulated=False, budget_purpose="daily"
            )
    # Other event sees deducted capacity: 60 + 200 + 200 = 460 > 400 -> BUDGET_BLOCKED.
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        budget.reserve(day, at, "ev-other", "select", "h4", simulated=False, budget_purpose="daily")

    # Resolving UNKNOWN via CANCELLED with a RESOLUTION item releases capacity cleanly.
    res_item = dict(pk="RESOLUTION", sk="RES#1", note="confirmed-unsent")
    assert budget.settle(t_unk, at, "CANCELLED", resolution=res_item) == 0
    assert store.get("RESOLUTION", "RES#1")["note"] == "confirmed-unsent"
    assert store.get("PROBE_DAY#" + cost_day, "TOTAL")["reserved_micro_usd"] == 0
    assert budget.reserve(
        day, at, "ev-other", "select", "h4", simulated=False, budget_purpose="daily"
    )


def test_reserve_rejects_provider_total_individual_caps_and_limit_mismatch(isolated):
    store, _ = isolated
    # --- 2027-01-14 (temporary window: OpenAI 3.5M, Google 0, total 3.5M) ---
    at_14 = BEFORE_CUTOVER
    day_14 = at_14.date()
    budget_14 = Budget(store, 4_000_000, 1000, 200)
    # Google cap is 0 -> rejected on empty day.
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        budget_14.reserve(
            day_14, at_14, "g-blocked", "article", "h", simulated=False, budget_purpose="daily"
        )
    # OpenAI exact boundary 3_500_000 (amount = 200): 3_499_801 fails, 3_499_800 succeeds.
    store.commit(
        _total_row(
            "2027-01-14",
            limit=4_000_000,
            spent=3_499_801,
            openai=(3_499_801, 0),
            allocation={"daily": {"openai": dict(spent=3_499_801, reserved=0)}},
        )
    )
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        budget_14.reserve(
            day_14, at_14, "o-over", "select", "h", simulated=False, budget_purpose="daily"
        )
    row = store.get("PROBE_DAY#2027-01-14", "TOTAL")
    row["spent_micro_usd"] = 3_499_800
    row["providers"]["openai"]["spent"] = 3_499_800
    row["allocation"]["daily"]["openai"]["spent"] = 3_499_800
    store.commit(row)
    budget_14.reserve(
        day_14, at_14, "o-exact", "select", "h", simulated=False, budget_purpose="daily"
    )
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        budget_14.reserve(
            day_14, at_14, "o-next", "select", "h", simulated=False, budget_purpose="daily"
        )

    # --- 2027-01-15 (standard: OpenAI 3.0M, Google 1.0M, total 4.0M) ---
    at_15 = AT_CUTOVER + timedelta(hours=1)
    day_15 = at_15.date()
    # select = 200 micro-USD (OpenAI), article = HELIUM.micros(1000, 200) = 3_000 micro-USD (Google)
    assert HELIUM.micros(1000, 200) == 3_000
    budget_15 = Budget(store, 4_000_000, 1000, 200)
    store.commit(
        _total_row(
            "2027-01-15",
            limit=4_000_000,
            spent=997_001,
            google=(997_001, 0),
            allocation={"daily": {"google": dict(spent=997_001, reserved=0)}},
        )
    )
    # Google provider cap exceeded (997_001 + 3_000 > 1_000_000), while OpenAI still succeeds.
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        budget_15.reserve(
            day_15, at_15, "g-cap", "article", "h", simulated=False, budget_purpose="daily"
        )
    budget_15.reserve(day_15, at_15, "o-ok", "select", "h", simulated=False, budget_purpose="daily")

    # Limit mismatch between Budget.limit_micro_usd and existing TOTAL["limit_micro_usd"].
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        Budget(store, 3_500_000, 1000, 200).reserve(
            day_15, at_15, "mismatch", "select", "h", simulated=False, budget_purpose="daily"
        )

    # --- 2027-01-16: Total ceiling (2.0M) binds before provider cap (1.0M Google / 3.0M OpenAI) ---
    at_16 = AT_CUTOVER + timedelta(days=1)
    day_16 = at_16.date()
    store.commit(
        _total_row(
            "2027-01-16",
            limit=2_000_000,
            spent=1_997_000,
            openai=(1_997_000, 0),
            allocation={"daily": {"openai": dict(spent=1_997_000, reserved=0)}},
        )
    )
    budget_16 = Budget(store, 2_000_000, 1000, 200)
    # Exact remaining 3_000 fits Google article; next 200 OpenAI select fails total ceiling.
    budget_16.reserve(
        day_16, at_16, "g-fits-total", "article", "h", simulated=False, budget_purpose="daily"
    )
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        budget_16.reserve(
            day_16, at_16, "o-hits-total", "select", "h", simulated=False, budget_purpose="daily"
        )

    # --- 2027-01-17: Development 20% cap exact boundary vs daily ---
    at_17 = AT_CUTOVER + timedelta(days=2)
    day_17 = at_17.date()
    # limit=4_000_000 -> google dev quota = 200_000; article cost = 3_000.
    store.commit(
        _total_row(
            "2027-01-17",
            limit=4_000_000,
            spent=197_001,
            google=(197_001, 0),
            allocation={"development": {"google": dict(spent=197_001, reserved=0)}},
        )
    )
    budget_17 = Budget(store, 4_000_000, 1000, 200)
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        budget_17.reserve(
            day_17, at_17, "dev-over", "article", "h", simulated=False, budget_purpose="dev"
        )
    # Daily work still succeeds against remaining Google cap.
    budget_17.reserve(
        day_17, at_17, "daily-ok", "article", "h", simulated=False, budget_purpose="daily"
    )

    # --- 2027-01-18: Unattributed TOTAL fails check_provider_totals ---
    at_18 = AT_CUTOVER + timedelta(days=3)
    day_18 = at_18.date()
    store.commit(
        dict(
            pk="PROBE_DAY#2027-01-18",
            sk="TOTAL",
            limit_micro_usd=4_000_000,
            spent_micro_usd=500,
            reserved_micro_usd=0,
            providers={},
        )
    )
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        Budget(store, 4_000_000, 1000, 200).reserve(
            day_18, at_18, "unattr", "select", "h", simulated=False, budget_purpose="daily"
        )


def test_probe_stop_reasons_retry_precedence_and_dev_isolation(isolated):
    store, _ = isolated
    at = AT_CUTOVER + timedelta(hours=12)
    day = at.date()
    now_ms = millis(at)
    budget = Budget(store, 4_000_000, 1000, 200)

    # 1) Provider-level PROBE_STOP reason mapping.
    for stored_reason, expected_hold in (
        ("AUTH_BLOCKED", "AUTH_BLOCKED"),
        ("BILLING_BLOCKED", "BILLING_BLOCKED"),
        ("COST_OVERRUN", "COST_OVERRUN"),
        ("CUSTOM_STOP", "ROUTE_BLOCKED"),
        ("", "ROUTE_BLOCKED"),
    ):
        row = store.get("PROBE_STOP", "openai") or dict(pk="PROBE_STOP", sk="openai")
        store.commit(dict(row, stopped=True, reason=stored_reason, retry_at=0))
        with pytest.raises(Hold, match=expected_hold):
            budget.reserve(
                day, at, "p-stop", "select", "h", simulated=False, budget_purpose="daily"
            )

    # Simulated reservation completely ignores PROBE_STOP.
    budget.reserve(day, at, "sim-ok", "select", "h", simulated=True)

    # 2) Provider-level precedence: retry_at > now_ms raises RETRY_BLOCKED even when stopped=True.
    row = store.get("PROBE_STOP", "openai")
    store.commit(dict(row, stopped=True, reason="AUTH_BLOCKED", retry_at=now_ms + 1))
    with pytest.raises(Hold, match="RETRY_BLOCKED"):
        budget.reserve(day, at, "p-retry", "select", "h", simulated=False, budget_purpose="daily")

    # When unstopped, retry_at == now_ms is allowed while retry_at == now_ms + 1 is blocked.
    row = store.get("PROBE_STOP", "openai")
    store.commit(dict(row, stopped=False, reason="", retry_at=now_ms))
    t_ok = budget.reserve(
        day, at, "p-at-exact-retry", "select", "h", simulated=False, budget_purpose="daily"
    )
    budget.settle(t_ok, at, "CANCELLED")

    # 3) dev_<provider> stop & retry isolation and precedence:
    # stopped=True is checked before retry_at on dev_stop and maps to ROUTE_BLOCKED.
    store.commit(
        dict(
            pk="PROBE_STOP",
            sk="dev_google",
            stopped=True,
            reason="COST_OVERRUN",
            retry_at=now_ms + 60_000,
        )
    )
    with pytest.raises(Hold, match="ROUTE_BLOCKED"):
        budget.reserve(day, at, "dev-g", "article", "h", simulated=False, budget_purpose="dev")
    # Daily google reservation is unaffected by dev_google stop.
    t_daily = budget.reserve(
        day, at, "daily-g", "article", "h", simulated=False, budget_purpose="daily"
    )
    budget.settle(t_daily, at, "CANCELLED")

    # dev_<provider> retry_at blocks only budget_purpose="dev".
    dev_row = store.get("PROBE_STOP", "dev_google")
    store.commit(dict(dev_row, stopped=False, retry_at=now_ms + 1))
    with pytest.raises(Hold, match="RETRY_BLOCKED"):
        budget.reserve(
            day, at, "dev-g-retry", "article", "h", simulated=False, budget_purpose="dev"
        )
    t_daily2 = budget.reserve(
        day, at, "daily-g2", "article", "h", simulated=False, budget_purpose="daily"
    )
    budget.settle(t_daily2, at, "CANCELLED")

    # 4) Settling a development attempt with AUTH_BLOCKED / BILLING_BLOCKED escalates to
    # global PROBE_STOP/<provider>, blocking both daily and development.
    dev_row = store.get("PROBE_STOP", "dev_google")
    store.commit(dict(dev_row, stopped=False, retry_at=0))
    t_auth = budget.reserve(
        day, at, "dev-auth", "article", "h", simulated=False, budget_purpose="dev"
    )
    budget.settle(t_auth, at, "STOPPED", stop_route=True, reason="AUTH_BLOCKED")
    assert store.get("PROBE_STOP", "google")["stopped"] is True
    assert store.get("PROBE_STOP", "google")["reason"] == "AUTH_BLOCKED"
    assert not store.get("PROBE_STOP", "dev_google").get("stopped")
    with pytest.raises(Hold, match="AUTH_BLOCKED"):
        budget.reserve(
            day, at, "daily-blocked", "article", "h", simulated=False, budget_purpose="daily"
        )


def test_real_day_vs_virtual_and_simulated_day_keys(isolated, monkeypatch):
    store, clock = isolated
    at_14 = BEFORE_CUTOVER
    edition_day = date(2027, 1, 20)
    budget = Budget(store, 4_000_000, 1000, 200)

    # 1) simulated=True writes EDIT#<day> and DAY#<cost_day>, and ignores temporary limits.
    t_sim = budget.reserve(
        edition_day, at_14, "ev-1", "article", "h-sim", simulated=True, budget_purpose="dev"
    )
    assert t_sim.pk == "EDIT#2027-01-20"
    assert store.get("DAY#2027-01-14", "TOTAL")["reserved_micro_usd"] == HELIUM.micros(1000, 200)
    assert not store.get("PROBE_DAY#2027-01-14", "TOTAL")
    # Pending lock for simulated lives in EDIT#<day>, not PROBE_PENDING.
    assert list(store.query("EDIT#2027-01-20", "PENDING#"))
    assert not list(store.query("PROBE_PENDING", "PENDING#"))
    # Draft slot for simulated=True is always DRAFTS even with budget_purpose="dev".
    assert store.get("EDIT#2027-01-20", "DRAFTS")["events"] == ["ev-1"]
    assert not store.get("EDIT#2027-01-20", "DEV_DRAFTS")

    # 2) simulated=False writes PROBE#<day>, PROBE_PENDING, and PROBE_DAY#<cost_day> (decoupled from edition_day).
    t_paid = budget.reserve(
        edition_day, at_14, "ev-1", "select", "h-paid", simulated=False, budget_purpose="daily"
    )
    assert t_paid.pk == "PROBE#2027-01-20"
    assert store.get("PROBE_DAY#2027-01-14", "TOTAL")["reserved_micro_usd"] == LUNA.micros(
        1000, 200
    )
    assert list(store.query("PROBE_PENDING", "PENDING#"))
    assert budget.totals(edition_day, simulated=True) == (0, HELIUM.micros(1000, 200))
    assert budget.totals(edition_day, simulated=False) == (0, LUNA.micros(1000, 200))
    budget.settle(t_paid, at_14, "CANCELLED")

    # 3) Window manual run: virtual day/now vs real JST clock -> PROBE_DAY#<real_day>, budget_purpose="manual".
    clock.at = AT_CUTOVER + timedelta(hours=2)  # real JST day = 2027-01-15
    run = begin(isolated, monkeypatch, day=date(2026, 12, 20))
    w_store, w_sim, w_permit = shared_run.session(run)
    virtual_due = date(2026, 12, 21)
    w_budget = Budget(w_store, w_permit.limit, 1000, 200)
    with shared_io.isolated(w_store, w_sim, inputs(run)):
        t_win = w_budget.reserve(
            virtual_due,
            w_sim.now(),
            "ev-win",
            "article",
            "h-win",
            route=SOL,
            simulated=False,
            budget_purpose="manual",
        )
    assert t_win.pk == "PROBE#2026-12-21"
    attempt_row = w_store.get(t_win.pk, t_win.sk)
    assert attempt_row["cost_day"] == "2027-01-15"
    assert attempt_row["budget_purpose"] == "manual"
    assert attempt_row["development"] is False
    assert store.get("PROBE_DAY#2027-01-15", "TOTAL")["reserved_micro_usd"] == SOL.micros(1000, 200)
    assert not store.get("PROBE_DAY#2026-12-20", "TOTAL")


def test_draft_slot_key_and_reserve_storage_keys_current_behavior(
    env, isolated, make_run, monkeypatch
):
    day = date(2027, 1, 16)
    at = datetime(2027, 1, 16, 12, tzinfo=JST)

    # Post-#172: draft_slot_key depends strictly on explicit budget_purpose, never on storage keys.
    dev_store = make_run(purpose="dev").store
    assert draft_slot_key(dev_store, day, purpose="daily") == "DRAFTS"
    assert draft_slot_key(dev_store, day, purpose="dev") == "DEV_DRAFTS"
    assert draft_slot_key(dev_store, day, purpose="manual") == "MANUAL_DRAFTS"
    for purpose in ("daily", "rehearsal"):
        fake_daily = SimpleNamespace(settings=DailyLedger(purpose), partition=lambda pk: pk)
        assert draft_slot_key(fake_daily, day, purpose="daily") == "DRAFTS"
        assert draft_slot_key(fake_daily, day, purpose="dev") == "DEV_DRAFTS"
        assert draft_slot_key(fake_daily, day, purpose="manual") == "MANUAL_DRAFTS"
    with mock_aws():
        c = fixture_client()
        c.create_table(
            TableName=PilotLedger.table,
            KeySchema=[
                dict(AttributeName="pk", KeyType="HASH"),
                dict(AttributeName="sk", KeyType="RANGE"),
            ],
            AttributeDefinitions=[dict(AttributeName=k, AttributeType="S") for k in ("pk", "sk")],
            BillingMode="PAY_PER_REQUEST",
        )
        pilot_store = Store(c, PilotLedger())
        assert draft_slot_key(pilot_store, day, purpose="daily") == "DRAFTS"
        assert draft_slot_key(pilot_store, day, purpose="dev") == "DEV_DRAFTS"

    # OperationsLedger("daily"): daily -> DRAFTS, dev -> DEV_DRAFTS (both share PROBE_DAY#<day>).
    daily_store, _ = env
    assert daily_store.partition("PROBE#" + day.isoformat()) == "DAILY#PROBE#" + day.isoformat()
    assert draft_slot_key(daily_store, day, purpose="daily") == "DRAFTS"
    assert draft_slot_key(daily_store, day, purpose="dev") == "DEV_DRAFTS"
    daily_budget = Budget(daily_store, 4_000_000, 1000, 200)
    daily_budget.reserve(day, at, "d-reg", "article", "h", simulated=False, budget_purpose="daily")
    daily_budget.reserve(day, at, "d-dev", "article", "h", simulated=False, budget_purpose="dev")
    assert daily_store.get("PROBE#" + day.isoformat(), "DRAFTS")["events"] == ["d-reg"]
    assert daily_store.get("PROBE#" + day.isoformat(), "DEV_DRAFTS")["events"] == ["d-dev"]

    # OperationsLedger("early"): daily -> DRAFTS, dev -> DEV_DRAFTS.
    early_store, clock = isolated
    assert draft_slot_key(early_store, day, purpose="daily") == "DRAFTS"
    assert draft_slot_key(early_store, day, purpose="dev") == "DEV_DRAFTS"

    # Draft cap (MAX_DRAFT_EVENTS=6) vs budgeted_supply (SUPPLY_EDITION = 2026-12-25):
    early_budget = Budget(early_store, 4_000_000, 1000, 200)
    before_supply = SUPPLY_EDITION - timedelta(days=1)
    for idx in range(MAX_DRAFT_EVENTS):
        early_budget.reserve(
            before_supply, at, f"pre-{idx}", "article", "h", simulated=False, budget_purpose="daily"
        )
    with pytest.raises(Hold, match="DRAFT_LIMIT"):
        early_budget.reserve(
            before_supply, at, "pre-7th", "article", "h", simulated=False, budget_purpose="daily"
        )

    # On/after SUPPLY_EDITION: scheduled daily exceeds 6 on DRAFTS,
    # while dev stays capped at 6 on isolated DEV_DRAFTS.
    for idx in range(MAX_DRAFT_EVENTS + 1):
        early_budget.reserve(
            SUPPLY_EDITION,
            at,
            f"sched-{idx}",
            "article",
            "h",
            simulated=False,
            budget_purpose="daily",
        )
    assert len(early_store.get("PROBE#" + SUPPLY_EDITION.isoformat(), "DRAFTS")["events"]) == 7
    for idx in range(MAX_DRAFT_EVENTS):
        early_budget.reserve(
            SUPPLY_EDITION,
            at,
            f"dev-{idx}",
            "article",
            "h",
            simulated=False,
            budget_purpose="dev",
        )
    with pytest.raises(Hold, match="DRAFT_LIMIT"):
        early_budget.reserve(
            SUPPLY_EDITION, at, "dev-7th", "article", "h", simulated=False, budget_purpose="dev"
        )
    assert len(early_store.get("PROBE#" + SUPPLY_EDITION.isoformat(), "DEV_DRAFTS")["events"]) == 6

    # Window Scoped store: manual writes to MANUAL_DRAFTS (never DRAFTS or DEV_DRAFTS).
    clock.at = at + timedelta(days=1)
    run = begin(isolated, monkeypatch, day=day)
    w_store, w_sim, w_permit = shared_run.session(run)
    assert draft_slot_key(w_store, day, purpose="manual") == "MANUAL_DRAFTS"
    with shared_io.isolated(w_store, w_sim, inputs(run)):
        Budget(w_store, w_permit.limit, 1000, 200).reserve(
            day,
            w_sim.now(),
            "w-ev",
            "article",
            "h",
            route=SOL,
            simulated=False,
            budget_purpose="manual",
        )
    assert w_store.get("PROBE#" + day.isoformat(), "MANUAL_DRAFTS")["events"] == ["w-ev"]
    assert not w_store.get("PROBE#" + day.isoformat(), "DRAFTS")
    assert not w_store.get("PROBE#" + day.isoformat(), "DEV_DRAFTS")


def test_duplicate_reservation_reexecution_rechecks_and_output_limit_replay(isolated):
    store, _ = isolated
    at = AT_CUTOVER + timedelta(hours=10, minutes=7)
    day = at.date()
    budget = Budget(store, 4_000_000, 1000, 200)

    # 1) Duplicate reservation while RESERVED -> OUTCOME_UNKNOWN;
    #    after DONE with output_limit reason -> replay same hash raises output_limit,
    #    different hash raises ALREADY_SETTLED.
    t1 = budget.reserve(
        day, at, "ev-out", "article", "hash-a", simulated=False, budget_purpose="daily"
    )
    with pytest.raises(Hold, match="OUTCOME_UNKNOWN"):
        budget.reserve(
            day, at, "ev-out", "article", "hash-a", simulated=False, budget_purpose="daily"
        )
    with pytest.raises(Hold, match="OUTCOME_UNKNOWN"):
        budget.completed(day, "ev-out", "article", "hash-a", simulated=False)

    budget.settle(t1, at, "DONE", usage=USAGE_SMALL, reason="ARTICLE_OUTPUT_LIMIT")
    done_row = budget.completed(day, "ev-out", "article", "hash-a", simulated=False)
    assert done_row["reason"] == "ARTICLE_OUTPUT_LIMIT"
    with pytest.raises(Hold, match="OUTCOME_UNKNOWN"):
        budget.completed(day, "ev-out", "article", "hash-other", simulated=False)
    with pytest.raises(Hold, match="OUTCOME_UNKNOWN"):
        budget.completed(day, "ev-out", "article", "hash-a", simulated=True)
    with pytest.raises(Hold, match="ARTICLE_OUTPUT_LIMIT"):
        budget.reserve(
            day, at, "ev-out", "article", "hash-a", simulated=False, budget_purpose="daily"
        )
    with pytest.raises(Hold, match="ALREADY_SETTLED"):
        budget.reserve(
            day, at, "ev-out", "article", "hash-b", simulated=False, budget_purpose="daily"
        )

    # 2) TEMPORARY_FAILURE -> 15-minute floor when retry_at=0, hash/route immutability, 3-try cap.
    t_tmp = budget.reserve(
        day,
        at,
        "ev-retry",
        "question",
        "h-q",
        route=HELIUM,
        simulated=False,
        budget_purpose="daily",
    )
    budget.settle(t_tmp, at, "TEMPORARY_FAILURE", retry_at=0)
    expected_floor = (millis(at) // 900_000 + 1) * 900_000
    assert store.get(t_tmp.pk, "RUN#" + t_tmp.key)["retry_at"] == expected_floor
    floor_dt = datetime.fromtimestamp(expected_floor / 1000, JST)
    with pytest.raises(Hold, match="RETRY_BLOCKED"):
        budget.reserve(
            day,
            floor_dt - timedelta(milliseconds=1),
            "ev-retry",
            "question",
            "h-q",
            route=HELIUM,
            simulated=False,
            budget_purpose="daily",
        )
    # Changing request_hash or route on retry is rejected.
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        budget.reserve(
            day,
            floor_dt,
            "ev-retry",
            "question",
            "h-changed",
            route=HELIUM,
            simulated=False,
            budget_purpose="daily",
        )
    with pytest.raises(Hold, match="ROUTE_DENIED"):
        budget.reserve(
            day,
            floor_dt,
            "ev-retry",
            "question",
            "h-q",
            route=replace(HELIUM, model="gemini-4-hydrogen", effort="low"),
            simulated=False,
            budget_purpose="daily",
        )
    # Attempt 2 and 3 succeed; 3rd TEMPORARY_FAILURE sets RUN to STOPPED.
    t_tmp2 = budget.reserve(
        day,
        floor_dt,
        "ev-retry",
        "question",
        "h-q",
        route=HELIUM,
        simulated=False,
        budget_purpose="daily",
    )
    assert t_tmp2.number == 2
    next_at = floor_dt + timedelta(minutes=20)
    budget.settle(t_tmp2, floor_dt, "TEMPORARY_FAILURE", retry_at=millis(next_at))
    t_tmp3 = budget.reserve(
        day,
        next_at,
        "ev-retry",
        "question",
        "h-q",
        route=HELIUM,
        simulated=False,
        budget_purpose="daily",
    )
    assert t_tmp3.number == 3
    final_at = next_at + timedelta(minutes=20)
    budget.settle(t_tmp3, next_at, "TEMPORARY_FAILURE", retry_at=millis(final_at))
    assert store.get(t_tmp3.pk, "RUN#" + t_tmp3.key)["status"] == "STOPPED"
    with pytest.raises(Hold, match="RETRY_BLOCKED"):
        budget.reserve(
            day,
            final_at,
            "ev-retry",
            "question",
            "h-q",
            route=HELIUM,
            simulated=False,
            budget_purpose="daily",
        )

    # 3) review_version recheck limits & cross-key PROBE_PENDING protection on stage="check".
    for bad_kwargs in (
        dict(stage="article", review_version=1, simulated=False, budget_purpose="daily"),
        dict(stage="check", review_version=0, simulated=False, budget_purpose="daily"),
        dict(stage="check", review_version=True, simulated=False, budget_purpose="daily"),
        dict(stage="check", review_version=1, simulated=True),
    ):
        with pytest.raises(Hold, match="ROUTE_DENIED"):
            budget.reserve(day, at, "ev-bad-rv", request_hash="h", **bad_kwargs)

    t_chk = budget.reserve(
        day, at, "ev-chk", "check", "h0", simulated=False, budget_purpose="daily"
    )
    # Different key (review_version=1) for same (event_id, stage) blocked by PROBE_PENDING.
    with pytest.raises(Hold, match="OUTCOME_UNKNOWN"):
        budget.reserve(
            day,
            at,
            "ev-chk",
            "check",
            "h1",
            simulated=False,
            review_version=1,
            budget_purpose="daily",
        )
    budget.settle(t_chk, at, "DONE", usage=USAGE_SMALL)

    # Recheck 1 with a TEMPORARY_FAILURE retry consumes only 1 of the 3 recheck slots.
    t_r1 = budget.reserve(
        day, at, "ev-chk", "check", "h1", simulated=False, review_version=1, budget_purpose="daily"
    )
    retry1 = at + timedelta(minutes=20)
    budget.settle(t_r1, at, "TEMPORARY_FAILURE", retry_at=millis(retry1))
    t_r1_retry = budget.reserve(
        day,
        retry1,
        "ev-chk",
        "check",
        "h1",
        simulated=False,
        review_version=1,
        budget_purpose="daily",
    )
    assert t_r1_retry.number == 2
    budget.settle(t_r1_retry, retry1, "DONE", usage=USAGE_SMALL)

    for rv in (2, 3):
        t_rv = budget.reserve(
            day,
            retry1,
            "ev-chk",
            "check",
            f"h{rv}",
            simulated=False,
            review_version=rv,
            budget_purpose="daily",
        )
        budget.settle(t_rv, retry1, "DONE", usage=USAGE_SMALL)

    with pytest.raises(Hold, match="RECHECK_LIMIT"):
        budget.reserve(
            day,
            retry1,
            "ev-chk",
            "check",
            "h4",
            simulated=False,
            review_version=4,
            budget_purpose="daily",
        )


def test_scheduled_editorial_context_expires_at_2027_01_15_midnight(isolated):
    store, _ = isolated
    day = date(2027, 1, 15)
    budget = Budget(store, 4_000_000, 1000, 200)
    # Entering scheduled_editorial before midnight activates OpenAI trial; crossing into 1/15
    # during reserve raises RESERVATION_DAY_CHANGED.
    with scheduled_editorial(store, BEFORE_CUTOVER):
        with pytest.raises(Hold, match="RESERVATION_DAY_CHANGED"):
            budget.reserve(
                day,
                AT_CUTOVER,
                "midnight-race",
                "article",
                "h",
                route=SOL,
                simulated=False,
                budget_purpose="daily",
            )
        t_before = budget.reserve(
            day,
            BEFORE_CUTOVER,
            "before-mid",
            "article",
            "h",
            route=SOL,
            simulated=False,
            budget_purpose="daily",
        )
        assert store.get(t_before.pk, t_before.sk)["editorial_trial"] is True
        assert store.get(t_before.pk, t_before.sk)["cost_day"] == "2027-01-14"
    # Entering scheduled_editorial at 2027-01-15 00:00 JST is a no-op -> standard HELIUM route.
    with scheduled_editorial(store, AT_CUTOVER):
        t_after = budget.reserve(
            day,
            AT_CUTOVER,
            "after-mid",
            "article",
            "h",
            route=HELIUM,
            simulated=False,
            budget_purpose="daily",
        )
        assert "editorial_trial" not in store.get(t_after.pk, t_after.sk)
        assert store.get(t_after.pk, t_after.sk)["cost_day"] == "2027-01-15"


# ---------------------------------------------------------------------------
# 3. src/pjt03/operations/budget_status.py & console.py::api_costs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("day", "limit", "row", "expected"),
    [
        # Cutover day (2026-12-26): prior google usage is exempt from google cap=0 check.
        ("2026-12-26", 4_000_000, _total_row("2026-12-26", spent=100, google=(100, 0)), "OK"),
        ("2026-12-26", 4_000_000, _total_row("2026-12-26", reserved=100, google=(0, 100)), "OK"),
        # Non-cutover temporary window day (2027-01-14): google cap=0 triggers on any non-zero.
        ("2027-01-14", 4_000_000, _total_row("2027-01-14", google=(0, 0)), "OK"),
        ("2027-01-14", 4_000_000, _total_row("2027-01-14", reserved=1, google=(0, 1)), "AT_LIMIT"),
        ("2027-01-14", 4_000_000, _total_row("2027-01-14", spent=1, google=(1, 0)), "EXCEEDED"),
        # 2027-01-14 OpenAI exact boundaries (3.5M).
        (
            "2027-01-14",
            4_000_000,
            _total_row("2027-01-14", spent=3_499_999, openai=(3_499_999, 0)),
            "OK",
        ),
        (
            "2027-01-14",
            4_000_000,
            _total_row("2027-01-14", spent=3_499_999, reserved=1, openai=(3_499_999, 1)),
            "AT_LIMIT",
        ),
        (
            "2027-01-14",
            4_000_000,
            _total_row("2027-01-14", spent=3_500_001, openai=(3_500_001, 0)),
            "EXCEEDED",
        ),
        # 2027-01-15 post-window boundaries: OpenAI 3.0M, Google 1.0M, total 4.0M.
        (
            "2027-01-15",
            4_000_000,
            _total_row("2027-01-15", spent=2_999_999, openai=(2_999_999, 0)),
            "OK",
        ),
        (
            "2027-01-15",
            4_000_000,
            _total_row("2027-01-15", spent=2_999_999, reserved=1, openai=(2_999_999, 1)),
            "AT_LIMIT",
        ),
        (
            "2027-01-15",
            4_000_000,
            _total_row("2027-01-15", spent=3_000_001, openai=(3_000_001, 0)),
            "EXCEEDED",
        ),
        (
            "2027-01-15",
            4_000_000,
            _total_row("2027-01-15", spent=999_999, google=(999_999, 0)),
            "OK",
        ),
        (
            "2027-01-15",
            4_000_000,
            _total_row("2027-01-15", reserved=1_000_000, google=(0, 1_000_000)),
            "AT_LIMIT",
        ),
        (
            "2027-01-15",
            4_000_000,
            _total_row("2027-01-15", spent=1_000_001, google=(1_000_001, 0)),
            "EXCEEDED",
        ),
        # EXCEEDED on one provider wins over AT_LIMIT on another.
        (
            "2027-01-15",
            4_000_000,
            _total_row(
                "2027-01-15",
                spent=3_000_001,
                reserved=1_000_000,
                openai=(3_000_001, 0),
                google=(0, 1_000_000),
            ),
            "EXCEEDED",
        ),
        # Structural / validation failures return UNKNOWN.
        (
            "2027-01-15",
            4_000_000,
            dict(_total_row("2027-01-15", spent=10, openai=(10, 0)), sk="OTHER"),
            "UNKNOWN",
        ),
        ("bad-date", 4_000_000, {}, "UNKNOWN"),
        (
            "2027-01-15",
            4_000_000,
            _total_row("2027-01-15", spent=10, openai=(10, 0), allocation=[]),  # type: ignore[arg-type]
            "UNKNOWN",
        ),
    ],
)
def test_daily_budget_status_cutover_and_warning_boundaries(day, limit, row, expected):
    assert daily_budget_status(limit, row, day=day) == expected


def test_provider_ceilings_combines_dev_and_replay_grants_capped_by_limit():
    day = "2026-12-22"
    row = _total_row(
        day,
        google_dev_grant=dict(day=day, extra_micro_usd=250_000),
        google_replay_grant=dict(
            day=day, edition="2026-12-23", extra_micro_usd=750_000, events=["a" * 64]
        ),
    )
    assert provider_ceilings(4_000_000, row, day=day) == {
        "openai": 3_000_000,
        "google": 2_000_000,
    }
    assert provider_ceilings(1_500_000, row, day=day) == {
        "openai": 1_500_000,
        "google": 1_500_000,
    }


def test_api_costs_monthly_daily_aggregation_and_jan15_cutover_scheduled_vs_manual(
    env, isolated, monkeypatch
):
    # Missing SETUP/READY raises 403 FORBIDDEN.
    unready_store, unready_clock = env
    with pytest.raises(ApiError) as exc:
        api_costs(unready_store, unready_clock)
    assert (exc.value.status, exc.value.code) == (403, "FORBIDDEN")

    store, clock = isolated
    # Seed previous month (ignored), earlier days in Jan, Jan 14, Jan 15, and future Jan 16 (ignored).
    store.commit(_total_row("2026-12-31", spent=999_999, openai=(999_999, 0)))
    store.commit(
        _total_row(
            "2027-01-02",
            spent=100_000,
            reserved=20_000,
            openai=(100_000, 20_000),
            google_dev_grant=dict(day="2027-01-02", extra_micro_usd=250_000),
        )
    )
    store.commit(
        _total_row(
            "2027-01-14",
            spent=50_000,
            reserved=10_000,
            openai=(50_000, 10_000),
            allocation={"development": {"openai": dict(spent=50_000, reserved=10_000)}},
        )
    )
    store.commit(
        _total_row(
            "2027-01-15",
            spent=40_000,
            reserved=5_000,
            openai=(30_000, 0),
            google=(10_000, 5_000),
            allocation={
                "daily": {
                    "openai": dict(spent=30_000, reserved=0),
                    "google": dict(spent=10_000, reserved=0),
                },
                "development": {"google": dict(spent=0, reserved=5_000)},
            },
            google_dev_grant=dict(day="2027-01-15", extra_micro_usd=100_000),
        )
    )
    store.commit(_total_row("2027-01-16", spent=777_777, openai=(777_777, 0)))

    # 1) Scheduled view on 2027-01-14 23:59:59 JST:
    #    month sums Jan 02 + Jan 14 only (ignores Dec 31, Jan 15, Jan 16); manual=False (20% dev).
    clock.at = BEFORE_CUTOVER
    c14 = api_costs(store, clock)
    assert c14["day"] == "2027-01-14"
    assert c14["incomplete"] is False
    assert c14["total"] == dict(
        today=50_000, reserved=10_000, month=150_000, month_reserved=30_000, ceiling=3_500_000
    )
    assert c14["providers"]["openai"] == dict(
        today=50_000, reserved=10_000, month=150_000, month_reserved=30_000, ceiling=3_500_000
    )
    assert c14["providers"]["google"] == dict(
        today=0, reserved=0, month=0, month_reserved=0, ceiling=0
    )
    assert c14["allocation"]["openai"]["development_limit"] == 700_000
    assert c14["allocation"]["openai"]["development_available"] == 640_000

    # 2) Scheduled view on 2027-01-15 00:00:00 JST:
    #    month accumulates Jan 02 + Jan 14 + Jan 15; ceilings switch to 4.0M / 3.0M / 1.1M (with today's grant).
    clock.at = AT_CUTOVER
    c15 = api_costs(store, clock)
    assert c15["day"] == "2027-01-15"
    assert c15["incomplete"] is False
    assert c15["total"] == dict(
        today=40_000, reserved=5_000, month=190_000, month_reserved=35_000, ceiling=4_000_000
    )
    assert c15["providers"]["openai"] == dict(
        today=30_000, reserved=0, month=180_000, month_reserved=30_000, ceiling=3_000_000
    )
    assert c15["providers"]["google"] == dict(
        today=10_000, reserved=5_000, month=10_000, month_reserved=5_000, ceiling=1_100_000
    )
    assert c15["allocation"]["openai"]["development_limit"] == 600_000
    assert c15["allocation"]["google"]["development_limit"] == 300_000
    assert c15["allocation"]["google"]["development_available"] == 295_000

    # Earlier day's grant (Jan 02) does not leak into a later day with no row (Jan 17).
    clock.at = datetime(2027, 1, 17, 9, tzinfo=JST)
    c17 = api_costs(store, clock)
    assert c17["total"]["today"] == 0 and c17["total"]["reserved"] == 0
    assert c17["total"]["month"] == 190_000 + 777_777
    assert c17["providers"]["google"]["ceiling"] == 1_000_000

    # 3) Manual Window store: uses real clock (ignoring virtual clock), keeps 20% dev limit,
    #    and exposes manual_available up to shared daily/provider ceilings.
    clock.at = BEFORE_CUTOVER
    run = begin(isolated, monkeypatch, day=date(2026, 12, 20))
    w_store, w_sim, _ = shared_run.session(run)
    m14 = api_costs(w_store, w_sim)
    assert m14["day"] == "2027-01-14"
    assert m14["total"]["ceiling"] == 3_500_000
    assert m14["allocation"]["openai"]["development_limit"] == 700_000
    assert m14["allocation"]["openai"]["manual_available"] == 3_440_000

    clock.at = AT_CUTOVER
    m15 = api_costs(w_store, w_sim)
    assert m15["day"] == "2027-01-15"
    assert m15["total"]["ceiling"] == 3_500_000
    assert m15["providers"]["openai"]["ceiling"] == 3_000_000
    assert m15["providers"]["google"]["ceiling"] == 1_100_000
    assert m15["allocation"]["openai"]["development_limit"] == 600_000
    assert m15["allocation"]["google"]["development_limit"] == 300_000
    assert m15["allocation"]["openai"]["manual_available"] == 2_970_000
    assert m15["allocation"]["google"]["manual_available"] == 1_085_000


@pytest.mark.parametrize(
    ("rows", "query_at", "expected_incomplete"),
    [
        # Unattributed spent on today -> incomplete=True, allocation=None.
        (
            [
                dict(
                    pk="PROBE_DAY#2027-01-15", sk="TOTAL", spent_micro_usd=500, reserved_micro_usd=0
                )
            ],
            AT_CUTOVER,
            True,
        ),
        # Unattributed reserved on today -> incomplete=True, allocation=None.
        (
            [
                dict(
                    pk="PROBE_DAY#2027-01-15", sk="TOTAL", spent_micro_usd=0, reserved_micro_usd=500
                )
            ],
            AT_CUTOVER,
            True,
        ),
        # Clean today (or missing today), but unattributed spent earlier in the SAME month.
        (
            [
                dict(
                    pk="PROBE_DAY#2027-01-03",
                    sk="TOTAL",
                    spent_micro_usd=300,
                    reserved_micro_usd=0,
                    providers={"openai": dict(spent=200, reserved=0)},
                ),
                _total_row("2027-01-15", spent=100, openai=(100, 0)),
            ],
            AT_CUTOVER,
            True,
        ),
        # Clean today, but unattributed reserved earlier in the SAME month.
        (
            [
                dict(
                    pk="PROBE_DAY#2027-01-03",
                    sk="TOTAL",
                    spent_micro_usd=0,
                    reserved_micro_usd=300,
                    providers={"openai": dict(spent=0, reserved=100)},
                ),
            ],
            AT_CUTOVER,
            True,
        ),
        # Unknown provider (e.g. bedrock) excluded from provider_ceilings -> sum mismatch -> incomplete=True.
        (
            [
                _total_row(
                    "2027-01-15",
                    spent=100,
                    providers={"bedrock": dict(spent=100, reserved=0)},
                ),
            ],
            AT_CUTOVER,
            True,
        ),
        # Unattributed spend in PREVIOUS month does not taint current month.
        (
            [
                dict(
                    pk="PROBE_DAY#2026-12-31",
                    sk="TOTAL",
                    spent_micro_usd=999,
                    reserved_micro_usd=0,
                ),
                _total_row("2027-01-15", spent=100, openai=(100, 0)),
            ],
            AT_CUTOVER,
            False,
        ),
    ],
)
def test_api_costs_incomplete_attribution_sets_allocation_none(
    isolated, rows, query_at, expected_incomplete
):
    store, clock = isolated
    for row in rows:
        store.commit(row)
    clock.at = query_at
    res = api_costs(store, clock)
    assert res["incomplete"] is expected_incomplete
    if expected_incomplete:
        assert res["allocation"] is None
    else:
        assert res["allocation"] is not None
        assert res["total"]["month"] == 100
