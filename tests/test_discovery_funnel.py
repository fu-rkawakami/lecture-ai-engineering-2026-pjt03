"""Operator visibility, using fixed responses and no public traffic."""

from test_early_discovery import request_draft, services
from test_early_operations import isolated as isolated
from test_operations import call, wake
from test_operations import env as env

from pjt03.common.clock import millis
from pjt03.daily import early, funnel, jobs, pipeline


def test_both_kinds_and_next_issue_awaiting_review(isolated, monkeypatch):
    store, clock = isolated
    services(isolated, monkeypatch)
    assert wake(isolated) == "WAITING"
    view = call(isolated, "admin/discovery")
    live = view["processing"]
    assert live["state"] == "WAITING" and live["reason"] == "AWAITING_PRIMARY"
    assert live["retry_at"] == millis(early.START.replace(hour=18, minute=3))
    assert live["counts"]["generated"] is None
    assert "funnel" not in view
    request_draft(isolated, view)
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    view = call(isolated, "admin/discovery")
    measured = view["funnel"]["counts"]
    assert measured == view["processing"]["counts"]
    assert measured["fetched"] == sum(r["count"] for r in view["routes"])
    assert measured["merged"] == view["progress"]["merged"]
    assert measured["duplicates"] == 1
    assert measured["in_window"] == measured["merged"] + measured["duplicates"]
    for field in ("evidence", "fresh", "generated", "checked", "drafted"):
        assert measured[field] == 2
    assert measured["judge_hold"] == measured["validation_hold"] == 0
    clock.at = early.START.replace(day=17, hour=16)
    old = store.get("NIGHT", "2026-12-17")
    assert old["initial_supply"] == dict(papers=1, products=0, assisted=1)
    store.commit(
        dict(
            pk="NIGHT",
            sk="2026-12-18",
            grant=old["grant"],
            route_plan=old["route_plan"],
            state="WAITING",
            reason="BUDGET_BLOCKED",
            retry_at=0,
        )
    )
    updated = call(isolated, "admin/discovery")
    assert updated["funnel"] == view["funnel"]
    current = updated["processing"]
    assert current["day"] == "2026-12-18" and current["reason"] == "BUDGET_BLOCKED"
    assert current["retry_at"] is None and current["counts"]["drafted"] is None
    clock.at = early.START.replace(day=18, hour=7)
    closed = call(isolated, "admin/discovery")
    assert closed["funnel"] == view["funnel"]
    assert closed["processing"] == current


def test_paused_at_judge_is_not_a_judge_rejection(isolated, monkeypatch):
    _, clock = isolated
    services(isolated, monkeypatch)
    assert wake(isolated) == "WAITING"
    original = jobs.Calls.__call__

    def pause(self, event, stage, **kwargs):
        if stage == "check":
            raise jobs.Pause("BUDGET_BLOCKED")
        return original(self, event, stage, **kwargs)

    monkeypatch.setattr(jobs.Calls, "__call__", pause)
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "WAITING"
    view = call(isolated, "admin/discovery")
    current = view["processing"]
    assert current["counts"]["generated"] == 1
    assert current["counts"]["checked"] is current["counts"]["judge_hold"] is None
    assert current["reason"] == "BUDGET_BLOCKED"
    assert "funnel" not in view


def test_legacy_and_invalid_records_hide_unmeasured_values():
    stages = dict.fromkeys(pipeline.FIELDS, 0)
    stages.update(passed=2, judge_hold=1, validation_hold=3, check_error=1)
    old = funnel.counts(dict(state="DONE", pipeline=stages))
    assert old["generated"] == 7 and old["checked"] == 6
    assert old["fetched"] is old["evidence"] is None
    stages["repaired"] = 1
    assert funnel.counts(dict(state="DONE", pipeline=stages))["checked"] is None
    bad = funnel.processing(
        dict(state="FAILED", reason="private", funnel=dict(fetched=-1, merged=True, raw="private")),
        "2026-12-17",
    )
    assert all(v is None for v in bad["counts"].values())
    assert bad["reason"] == "OTHER" and "private" not in str(bad)


def test_stale_input_is_not_a_duplicate_and_overflow_is_unmeasured():
    from types import SimpleNamespace

    old = SimpleNamespace(event_id="stale")
    tally = funnel.Tally([old], [], [], [old])
    run = dict(state="DONE", durability_dated_count=2)
    board = dict(
        view=dict(
            items=[dict(verified=False)],
            total=1,
            routes=[
                dict(id="durability", status="DONE", count=170),
                dict(id="arxiv", status="EMPTY", count=0),
            ],
        )
    )
    funnel.capture(run, board, tally)
    data = funnel.counts(run)
    assert data["fetched"] == 171 and data["in_window"] == 3
    assert data["duplicates"] == 1 and data["merged"] == 2
    assert data["evidence"] == 1 and data["fresh"] == 0
    board["view"]["total"] = 2
    funnel.capture(run, board, tally)
    data = funnel.counts(run)
    assert data["duplicates"] is data["merged"] is data["evidence"] is None


def test_current_stops_ignore_cleared_history_and_redact_unknown_codes(isolated, monkeypatch):
    store, clock = isolated
    services(isolated, monkeypatch)
    store.commit(
        dict(pk="PROBE_STOP", sk="web_search", stopped=True, reason="COST_OVERRUN"),
        dict(pk="PROBE_STOP", sk="google", stopped=False, reason="BILLING_BLOCKED"),
        dict(pk="PROBE_STOP", sk="dev_google", stopped=True, reason="private"),
    )
    assert call(isolated, "admin/discovery")["active_stops"] == {
        "web_search": "COST_OVERRUN",
        "dev_google": "ROUTE_BLOCKED",
    }
