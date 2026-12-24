import pytest

from scripts.replay_coverage import compare


def days(*inputs):
    return {
        f"2026-12-{i:02}": dict(products=n, carryable=c, papers=p, tested=n)
        for i, (n, c, p) in enumerate(inputs, 1)
    }


def test_no_borrowing_forward_and_no_second_carry():
    window = days((0, 0, 0), (3, 2, 0), (0, 0, 0), (0, 0, 0))
    rows = compare(window, reserve=2)
    assert [r["filled"] for r in rows] == [0, 1, 2, 0]
    assert [r["saved"] for r in rows] == [0, 2, 0, 0]
    assert sum(r["filled"] for r in rows) == 3


def test_missing_papers_are_not_zero_and_break_carry():
    window = days((2, 2, 1), (0, 0, None), (0, 0, 0), (0, 0, 1))
    rows = compare(window, mixed=True)
    assert [r["filled"] for r in rows] == [3, 0, 1]
    assert [r["filled"] for r in compare(window)] == [1, 1, 0, 0]


def test_freshness_cap_and_floor():
    window = days((2, 1, 4), (1, 0, 0), (0, 0, 0), (2, 2, 0))
    rows = compare(window, mixed=True, floor=2)
    assert [r["filled"] for r in rows] == [5, 2, 0, 2]
    assert rows[0]["fresh"] == 6
    assert sum(r["filled"] + r["overflow"] for r in rows) == 9
    assert compare(window, mixed=True, reserve=0)[0]["overflow"] == 1
    assert [r["filled"] for r in compare(days((2, 0, 0), (0, 0, 0)))] == [2, 0]


def test_reject_unverified_counts_and_date_gaps():
    for values in ((1, 2, 0), (-1, 0, 0), (1, True, 0), (1, 1, -1)):
        with pytest.raises(ValueError):
            compare(days(values), mixed=True)
    window = days(*[(1, 1, 1)] * 3)
    del window["2026-12-02"]
    with pytest.raises(ValueError):
        compare(window)


def test_use_yesterdays_reserve_before_moving_a_different_paper():
    window = days((2, 2, 4), (0, 0, 1), (0, 0, 0))
    for data in window.values():
        data["paper_carryable"] = data["papers"]
    assert [r["filled"] for r in compare(window, mixed=True)] == [5, 2, 0]
    rows = compare(window, mixed=True, include_paper_reserve=True)
    assert [r["filled"] for r in rows] == [5, 1, 1]
    window["2026-12-02"]["paper_carryable"] = 0
    assert [r["filled"] for r in compare(window, mixed=True, include_paper_reserve=True)] == [
        5,
        2,
        0,
    ]
    window["2026-12-02"]["paper_carryable"] = 2
    with pytest.raises(ValueError):
        compare(window, mixed=True, include_paper_reserve=True)


def test_gap_matches_distinguish_observed_gaps_from_unsampled_dates():
    from scripts.replay_coverage import gap_matches

    days = {
        f"2026-12-0{i}": dict(products=n, carryable=0, tested=t, papers=p)
        for i, (n, t, p) in enumerate([(0, 1, None), (0, 0, 0), (1, 1, 0), (0, 2, 0)], 1)
    }
    observed = {"2026-12-01": 1, "2026-12-02": 2, "2026-12-03": 1}
    assert gap_matches(compare(days), observed) == {
        "2026-12-01": {"links": 1, "tested": True},
        "2026-12-02": {"links": 2, "tested": False},
    }
    assert gap_matches(compare(days, mixed=True), observed) == {
        "2026-12-02": {"links": 2, "tested": False},
    }
    with pytest.raises(ValueError):
        gap_matches(compare(days), {"2026-12-01": True})
