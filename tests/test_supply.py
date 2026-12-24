from datetime import date

import pytest

from pjt03.daily import pipeline, supply


def night(papers, products, assisted=0, state="DONE"):
    stages = dict.fromkeys(pipeline.FIELDS, 0)
    stages["passed"] = papers + products + assisted
    return dict(
        state=state,
        pipeline=stages,
        initial_supply=dict(papers=papers, products=products, assisted=assisted),
    )


def test_origin_and_ambiguous_recovery():
    assert supply.origin(None) == "papers"
    for key in ("record_grant", "rule_id"):
        assert supply.origin({"rights": {key: "allowed"}}) == "products"
    for rights in ({"rule_id": "id", "replay_id": "replay"}, {"approval": "manual"}):
        assert supply.origin({"rights": rights}) == "assisted"
    assert supply.freeze({"a": None}) is None


def test_previously_unmeasured_is_unknown_unless_zero_and_proven():
    old = night(0, 0)
    old.pop("initial_supply")
    assert supply.measured(old) == supply.freeze({})
    old["pipeline"]["passed"] = 1
    assert supply.measured(old) is None
    assert supply.measured(night(1, 2, state="WAITING")) is None
    for bad in (1, -1, False, "0"):
        damaged = night(0, 0)
        damaged["initial_supply"]["papers"] = bad
        assert supply.measured(damaged) is None


def test_count_partial_and_zero_days_and_never_count_manual_recoveries():
    a, b = date(2026, 12, 21), date(2026, 12, 22)
    rows = {str(a): night(0, 0, 5, "PARTIAL"), str(b): night(2, 4)}
    result = supply.report(a, b, rows)
    assert result["target_met"] and result["mean"] == 3 and result["product_mean"] == 2
    assert result["zero_days"] == 1
    rows[str(b)] = night(5, 3)
    assert supply.report(a, b, rows)["target_met"] is False
    rows.pop(str(a))
    missing = supply.report(a, b, rows)
    assert missing["measured_days"] == 1 and missing["target_met"] is None
    assert missing["mean"] is None
    with pytest.raises(ValueError):
        supply.report(b, b, rows)


def test_seven_day_supply_counts_consistent_days_not_manual_backfills():
    start, end = date(2026, 12, 18), date(2026, 12, 24)
    rows = {f"2026-12-{d}": night(2, 3) for d in range(18, 24)}
    assert supply.report(start, end, rows)["week_met"] is None
    rows[str(end)] = night(0, 0, 5)
    assert supply.report(start, end, rows)["week_met"] is True
    rows[str(start)] = night(3, 2)
    result = supply.report(start, end, rows)
    assert result["five_with_three_days"] == 5
    assert result["week_met"] is False
