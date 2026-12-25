"""Regression tests for aggregate funnel consistency without live services."""

from pjt03.daily import funnel, pipeline


def _stages(**overrides):
    return dict.fromkeys(pipeline.FIELDS, 0) | overrides


def test_completed_pipeline_overrides_stale_counts_and_ambiguous_checked():
    run = dict(
        sk="2026-12-20",
        state="DONE",
        funnel=dict(generated=5, checked=5, drafted=5, judge_hold=0, validation_hold=0),
        discovery_progress=dict(day="2026-12-20", merged=10, fresh=8, drafted=17),
        pipeline=_stages(passed=6, judge_hold=2, validation_hold=1, check_error=1),
    )
    data = funnel.counts(run)
    assert data["generated"] == 10 and data["checked"] == 9 and data["drafted"] == 6
    assert data["judge_hold"] == 2 and data["validation_hold"] == 1
    run["pipeline"]["repaired"] = 1
    ambiguous = funnel.counts(run)
    assert ambiguous["generated"] == 10 and ambiguous["checked"] is None
    assert ambiguous["drafted"] == 6


def test_incomplete_and_legacy_suppress_5_5_17_stale_stages():
    for state in ("WAITING", "DONE"):
        run = dict(
            sk="2026-12-20",
            state=state,
            funnel=dict(generated=5, checked=5, drafted=5),
            discovery_progress=dict(day="2026-12-20", drafted=17),
        )
        data = funnel.counts(run)
        assert data["generated"] is data["checked"] is data["drafted"] is None
    bad = funnel.counts(dict(state="DONE", funnel=dict(generated=5, checked=8)))
    assert bad["generated"] is bad["checked"] is None
    invalid = funnel.counts(
        dict(funnel=dict(checked=3, drafted=2, judge_hold=2, validation_hold=1))
    )
    assert all(invalid[k] is None for k in ("checked", "drafted", "judge_hold", "validation_hold"))
    no_check = funnel.counts(dict(funnel=dict(generated=3, drafted=2, judge_hold=2)))
    assert no_check["generated"] is no_check["judge_hold"] is None
    bad_fresh = funnel.counts(dict(funnel=dict(merged=2, fresh=3, in_window=9, duplicates=7)))
    assert bad_fresh["merged"] is bad_fresh["fresh"] is bad_fresh["duplicates"] is None
    paused = funnel.counts(dict(state="WAITING", funnel=dict(generated=1)))
    assert paused["generated"] == 1 and paused["checked"] is paused["judge_hold"] is None


def test_reconciles_duplicates_and_hides_95_98_population_mismatch():
    run = dict(
        sk="2026-12-20",
        state="WAITING",
        funnel=dict(in_window=95, merged=90, duplicates=5),
        discovery_progress=dict(day="2026-12-20", merged=98, fresh=10, drafted=0),
    )
    data = funnel.counts(run)
    assert data["in_window"] == 95
    assert data["merged"] is data["duplicates"] is None
    assert run["discovery_progress"]["merged"] == 98
    stale_dup = funnel.counts(dict(funnel=dict(in_window=10, merged=8, duplicates=5)))
    assert stale_dup["merged"] == 8 and stale_dup["duplicates"] is None
    missing = funnel.counts(dict(funnel=dict(in_window=10, merged=None, duplicates=2)))
    assert missing["duplicates"] is None
    no_window = funnel.counts(dict(funnel=dict(merged=8, duplicates=0)))
    assert no_window["merged"] == 8 and no_window["duplicates"] is None
    exact = funnel.counts(dict(funnel=dict(in_window=10, merged=8, duplicates=2)))
    assert exact["merged"] == 8 and exact["duplicates"] == 2
    bool_merged = funnel.counts(dict(funnel=dict(in_window=10, merged=True, duplicates=9)))
    assert bool_merged["merged"] is bool_merged["duplicates"] is None
