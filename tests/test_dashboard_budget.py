"""Focused unit tests for daily_budget_status and one admin/desk integration check."""

import pytest
from test_operations import call, start
from test_operations import env as env

from pjt03.common.clock import JST
from pjt03.operations.budget_status import daily_budget_status, provider_ceilings
from pjt03.run_control.allocations import breakdown, effective_limit

DAY = "2026-12-22"
KEY = dict(pk="PROBE_DAY#" + DAY, sk="TOTAL")
DEV = dict(day=DAY, extra_micro_usd=250_000)
REPLAY = dict(day=DAY, edition="2026-12-23", extra_micro_usd=750_000, events=["a" * 64])
BAD_ALLOC = dict(daily=dict(openai=dict(spent=20, reserved=0)))


def _t(spent, res, o=None, g=None, **extra):
    provs = {k: dict(spent=v[0], reserved=v[1]) for k, v in (("openai", o), ("google", g)) if v}
    return dict(spent_micro_usd=spent, reserved_micro_usd=res, providers=provs, **extra)


@pytest.mark.parametrize(
    ("limit", "row", "expected"),
    [
        (None, {}, None),
        (0, {}, None),
        (1_000_000, None, "OK"),
        (1_000_000, {}, "OK"),
        (1_000_000, _t(600_000, 399_999, (400_000, 200_000), (200_000, 199_999)), "OK"),
        (1_000_000, _t(600_000, 400_000, (400_000, 200_000), (200_000, 200_000)), "AT_LIMIT"),
        (1_000_000, _t(700_000, 400_000, (500_000, 200_000), (200_000, 200_000)), "AT_LIMIT"),
        (1_000_000, _t(1_000_001, 0, (600_001, 0), (400_000, 0)), "EXCEEDED"),
        (4_000_000, _t(999_999, 0, g=(999_999, 0)), "OK"),
        (4_000_000, _t(600_000, 400_000, g=(600_000, 400_000)), "AT_LIMIT"),
        (4_000_000, _t(1_000_001, 0, g=(1_000_001, 0)), "EXCEEDED"),
        (4_000_000, _t(2_500_000, 500_000, o=(2_500_000, 500_000)), "AT_LIMIT"),
        (4_000_000, _t(3_000_001, 0, o=(3_000_001, 0)), "EXCEEDED"),
        (4_000_000, _t(1_100_000, 0, g=(1_100_000, 0), google_dev_grant=DEV, **KEY), "OK"),
        (4_000_000, _t(1_250_000, 0, g=(1_250_000, 0), google_dev_grant=DEV, **KEY), "AT_LIMIT"),
        (4_000_000, _t(1_500_000, 0, g=(1_500_000, 0), google_replay_grant=REPLAY, **KEY), "OK"),
        (
            4_000_000,
            _t(1_500_000, 250_000, g=(1_500_000, 250_000), google_replay_grant=REPLAY, **KEY),
            "AT_LIMIT",
        ),
        (1_000_000, dict(spent_micro_usd=12, reserved_micro_usd=4), "UNKNOWN"),
        (1_000_000, _t(100, 0, o=(60, 0)), "UNKNOWN"),
        (1_000_000, _t(0, 50, o=(0, 10)), "UNKNOWN"),
        (1_000_000, dict(_t(10, 0), providers={"bedrock": dict(spent=10, reserved=0)}), "UNKNOWN"),
        (1_000_000, _t(-1, 0, o=(-1, 0)), "UNKNOWN"),
        (1_000_000, _t(True, 0, o=(1, 0)), "UNKNOWN"),
        (4_000_000, _t(10, 0, o=(10, 0), limit_micro_usd=1_000_000), "UNKNOWN"),
        (4_000_000, _t(10, 0, g=(10, 0), google_dev_grant=dict(DEV, day="2026-12-99")), "UNKNOWN"),
        (4_000_000, _t(10, 0, o=(10, 0), allocation=BAD_ALLOC), "UNKNOWN"),
        (4_000_000, _t(0, 0, google_dev_grant="invalid"), "UNKNOWN"),
        (-1, {}, "UNKNOWN"),
        (True, {}, "UNKNOWN"),
        ("1000", {}, "UNKNOWN"),
        (1_000_000, [], "UNKNOWN"),
        (1_000_000, _t(0, 0, pk="PROBE_DAY#2026-12-20", sk="TOTAL"), "UNKNOWN"),
    ],
)
def test_daily_budget_status(limit, row, expected):
    assert daily_budget_status(limit, row, day=DAY) == expected


def test_admin_desk_reports_missing_day_and_overrun(env):
    store, clock = env
    start(env)
    assert call(env, "admin/desk")["metrics"]["budget_status"] == "OK"
    day = clock.now().astimezone(JST).date().isoformat()
    row = _t(1_000_001, 0, (600_001, 0), (400_000, 0), pk="PROBE_DAY#" + day, sk="TOTAL")
    store.commit(row)
    assert call(env, "admin/desk")["metrics"]["budget_status"] == "EXCEEDED"
    call(env, "admin/control", dict(enabled=False, revision=2))
    assert call(env, "admin/desk")["metrics"]["budget_status"] == "EXCEEDED"


CUT = "2026-12-26"
STD_CAPS, WIN_CAPS = {"openai": 3_000_000, "google": 1_000_000}, {"openai": 3_500_000, "google": 0}
OLD = dict(pk="PROBE_DAY#" + CUT, sk="TOTAL", limit_micro_usd=4_000_000)


@pytest.mark.parametrize(
    "limit,day,exp",
    [
        (4_000_000, "2026-12-25", 4_000_000),
        (4_000_000, CUT, 3_500_000),
        (4_000_000, "2027-01-14", 3_500_000),
        (4_000_000, "2027-01-15", 4_000_000),
        (2_000_000, CUT, 2_000_000),
        (3_500_000, "2027-01-14", 3_500_000),
    ],
)
def test_effective_limit_window(limit, day, exp):
    assert effective_limit(limit, day=day) == exp


@pytest.mark.parametrize(
    "limit,row,day,exp",
    [
        (4_000_000, None, "2026-12-25", STD_CAPS),
        (4_000_000, {}, CUT, WIN_CAPS),
        (4_000_000, {}, "2027-01-14", WIN_CAPS),
        (4_000_000, None, "2027-01-15", STD_CAPS),
        (2_000_000, {}, CUT, {"openai": 2_000_000, "google": 0}),
        (4_000_000, _t(0, 0, **OLD), CUT, WIN_CAPS),
    ],
)
def test_provider_ceilings_window(limit, row, day, exp):
    assert provider_ceilings(limit, row, day=day) == exp


@pytest.mark.parametrize(
    "day,limit,row,exp",
    [
        ("2026-12-25", 4_000_000, {}, "OK"),
        (CUT, 4_000_000, None, "OK"),
        (CUT, 4_000_000, _t(0, 0, g=(0, 0)), "OK"),
        (CUT, 4_000_000, _t(3_000_000, 0, (3_000_000, 0), (0, 0)), "OK"),
        ("2027-01-14", 4_000_000, {}, "OK"),
        ("2027-01-15", 4_000_000, {}, "OK"),
        ("2026-12-25", 4_000_000, _t(3_000_001, 0, (3_000_001, 0)), "EXCEEDED"),
        (CUT, 4_000_000, _t(3_000_001, 0, (3_000_001, 0)), "OK"),
        ("2027-01-14", 4_000_000, _t(3_500_000, 0, (3_500_000, 0)), "AT_LIMIT"),
        ("2027-01-14", 4_000_000, _t(3_500_001, 0, (3_500_001, 0)), "EXCEEDED"),
        ("2027-01-15", 4_000_000, _t(3_000_001, 0, (3_000_001, 0)), "EXCEEDED"),
        (CUT, 2_000_000, _t(1_999_999, 0, (1_999_999, 0)), "OK"),
        (CUT, 2_000_000, _t(2_000_000, 0, (2_000_000, 0)), "AT_LIMIT"),
        (CUT, 2_000_000, _t(2_000_001, 0, (2_000_001, 0)), "EXCEEDED"),
        (CUT, 4_000_000, _t(1_200_000, 0, (1_000_000, 0), (200_000, 0), **OLD), "OK"),
        (CUT, 4_000_000, _t(3_500_000, 0, (3_000_000, 0), (500_000, 0), **OLD), "AT_LIMIT"),
        (CUT, 4_000_000, _t(3_500_001, 0, (3_000_001, 0), (500_000, 0), **OLD), "EXCEEDED"),
    ],
)
def test_daily_budget_status_window(day, limit, row, exp):
    assert daily_budget_status(limit, row, day=day) == exp


@pytest.mark.parametrize(
    "day,limit,openai,google",
    [
        ("2026-12-25", 4_000_000, (3_000_000, 600_000), (1_000_000, 200_000)),
        (CUT, 4_000_000, (3_500_000, 700_000), (0, 0)),
        ("2027-01-14", 4_000_000, (3_500_000, 700_000), (0, 0)),
        ("2027-01-15", 4_000_000, (3_000_000, 600_000), (1_000_000, 200_000)),
        (CUT, 2_000_000, (2_000_000, 400_000), (0, 0)),
    ],
)
def test_breakdown_window(day, limit, openai, google):
    out = breakdown({}, limit, day=day)
    for name, exp in (("openai", openai), ("google", google)):
        assert (out[name]["daily_available"], out[name]["development_limit"]) == exp
        assert out[name]["development_available"] == exp[1]


def test_breakdown_prior_google_paid_on_cutover():
    daily = dict(openai=dict(spent=1_000_000, reserved=0), google=dict(spent=500_000, reserved=0))
    row = _t(1_500_000, 0, (1_000_000, 0), (500_000, 0), allocation=dict(daily=daily), **OLD)
    paid = breakdown(row, 4_000_000, day=CUT)
    o, g = paid["openai"], paid["google"]
    assert (o["daily_available"], o["development_limit"]) == (2_000_000, 700_000)
    assert o["development_available"] == 700_000
    assert g["daily"] == dict(spent=500_000, reserved=0)
    assert (g["daily_available"], g["development_limit"], g["development_available"]) == (0, 0, 0)
