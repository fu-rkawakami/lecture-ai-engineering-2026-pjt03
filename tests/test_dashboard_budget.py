"""Focused unit tests for daily_budget_status and one admin/desk integration check."""

import pytest
from test_operations import call, start
from test_operations import env as env

from pjt03.common.clock import JST
from pjt03.operations.budget_status import daily_budget_status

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
