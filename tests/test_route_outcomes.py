"""A healthy Web response cannot conceal missed discovery routes."""

from datetime import date
from types import SimpleNamespace

import pytest
from test_operations import env as env

from pjt03.common.clock import millis
from pjt03.common.config import digest, encoded
from pjt03.daily.desk import minute
from pjt03.daily.export import operations_input
from pjt03.daily.route_outcomes import capture
from pjt03.daily.web_check import _identity
from pjt03.evaluation import OPERATION
from pjt03.evaluation.metrics import operations
from pjt03.operations.discovery import BOARD
from pjt03.operations.insights import insights

DAY = OPERATION[0]
PLAN = dict(routes=["web_search", "hf_hub"])


def setup_board(store, rows, **updates):
    store.commit(dict(pk="SETUP", sk="READY", grant="g", discovery_plan=PLAN))
    if rows is not None:
        board = dict(
            pk=BOARD, sk=DAY, grant="g", plan=digest(encoded(PLAN)), view=dict(day=DAY, routes=rows)
        )
        board.update(updates)
        store.commit(board)
    return dict(pk="NIGHT", sk=DAY, grant="g", state="DONE", received=0, skipped=0)


@pytest.mark.parametrize(
    "updates", [None, dict(grant="old"), dict(plan="old"), dict(view=dict(day="old"))]
)
def test_unconfirmed_is_not_empty(env, updates):
    store, _ = env
    rows = [dict(id=r, status="EMPTY", count=0) for r in PLAN["routes"]]
    run = setup_board(store, None if updates is None else rows, **(updates or {}))
    capture(store, run)
    assert run["state"] == "PARTIAL"
    assert set(run["source_outcomes"]) == {"arxiv", "web_search.ja", "web_search.en", "hf_hub"}
    assert all(
        r["status"] == "UNRECORDED" and r["count"] is None for r in run["source_outcomes"].values()
    )
    assert run["route_outcomes"] == {
        r: dict(status="PENDING", count=None, reason="UNCONFIRMED") for r in PLAN["routes"]
    }


def test_awaiting_primary_does_not_become_partial_until_done(env):
    store, clock = env
    run = setup_board(
        store,
        [
            dict(id="web_search", status="HELD", count=0, reason="BUDGET_BLOCKED"),
            dict(
                id="hf_hub", status="PARTIAL", count=2, reason="private message", items=["private"]
            ),
        ],
    )
    run.update(state="WAITING", reason="AWAITING_PRIMARY")
    capture(store, run)
    store.commit(run)
    day = insights(store, clock.now(), "g")["days"][-1]
    assert day["awaiting_primary"] and day["state"] == "WAITING"
    assert day["route_outcomes"] == {
        "web_search": dict(status="HELD", count=None, reason="BUDGET_BLOCKED"),
        "hf_hub": dict(status="PARTIAL", count=2, reason="UNCONFIRMED"),
    }
    assert b"private" not in encoded(run)
    run.update(state="DONE")
    capture(store, run)
    assert run["state"] == "PARTIAL" and run["reason"] == "DISCOVERY_PARTIAL"


@pytest.mark.parametrize("failed", [True, False])
def test_missing_route_reduces_system_success_despite_timely_web(env, failed):
    store, clock = env
    rows = [
        dict(id="hf_hub", status="DONE", count=3),
        dict(id="web_search", status="EMPTY", count=0),
    ]
    if failed:
        rows[1].update(status="HELD", reason="BUDGET_BLOCKED")
    run = setup_board(store, rows)
    capture(store, run)
    assert run["state"] == ("PARTIAL" if failed else "DONE")
    store.commit(run)
    for day in OPERATION:
        at = millis(minute(date.fromisoformat(day), 7))
        issue = dict(
            pk="ISSUE",
            sk=day,
            grant="g",
            at=at,
            ids=[],
            seals=[],
            candidates=0,
            partial=day == DAY and failed,
        )
        check = dict(pk="WEB_CHECK", sk=day, at=at, issue=_identity(issue), state="OK")
        monitor = dict(pk="MONITOR", sk=day, state="OK", published=0)
        store.commit(issue, check, monitor)
    permit = SimpleNamespace(purpose="daily", grant="g", check=lambda now: None)
    exported = operations_input(store, permit, clock.now())["operations"]
    assert exported["days"][DAY]["route_outcomes"] == run["route_outcomes"]
    score = operations(exported)
    assert score["success"]["n"] == (13 if failed else 14)
    assert score["failures"] == ({"internal": 1} if failed else {})


def test_board_expiry_retains_counts_for_identical_plan_only(env, monkeypatch):
    store, _ = env
    run = setup_board(store, [dict(id=r, status="EMPTY", count=0) for r in PLAN["routes"]])
    capture(store, run)
    get = store.get
    monkeypatch.setattr(store, "get", lambda pk, sk: {} if pk == BOARD else get(pk, sk))
    capture(store, run)
    assert run["state"] == "DONE" and all(v["count"] == 0 for v in run["route_outcomes"].values())
    binding = get("SETUP", "READY")
    binding["discovery_plan"].update(policy_id="other")
    store.commit(binding)
    capture(store, run)
    assert run["state"] == "PARTIAL" and all(
        v["count"] is None for v in run["route_outcomes"].values()
    )


def test_one_hub_slot_fails_without_losing_other_sources(env, monkeypatch):
    from test_operations_discovery import run, setup

    store, _ = env
    get, _ = setup(env, monkeypatch)
    fetch = get.side_effect

    def flaky(url, *args, **kwargs):
        if "trendingScore" in url:
            raise OSError
        return fetch(url, *args, **kwargs)

    get.side_effect = flaky
    run(env)
    night = store.get("NIGHT", DAY)
    assert {k: v["status"] for k, v in night["route_outcomes"].items()} == dict(
        durability="DONE", hf_hub="PARTIAL", web_search="DONE"
    )
    assert night["state"] in {"PARTIAL", "WAITING"}


def test_no_plan_does_not_require_optional_routes(env):
    store, _ = env
    store.commit(dict(pk="SETUP", sk="READY", grant="g"))
    run = dict(pk="NIGHT", sk=DAY, grant="g", state="DONE")
    capture(store, run)
    assert run["state"] == "DONE" and "route_outcomes" not in run
    run.update(state="WAITING")
    capture(store, run)
    assert run["source_outcomes"]["arxiv"]["status"] == "PENDING"
    run.update(state="FAILED", reason="STALE_ISSUE")
    capture(store, run)
    assert run["source_outcomes"]["arxiv"]["status"] == "FAILED"
    assert run["source_outcomes"]["arxiv"]["count"] is None
    for status, count in (("EMPTY", 0), ("DONE", 3)):
        run["source_outcomes"] = {"arxiv": dict(status=status, count=count)}
        capture(store, run)
        assert run["source_outcomes"]["arxiv"] == dict(status=status, count=count)


@pytest.mark.parametrize(
    "counts", [None, {}, {"pinned": 1}, {"unknown": 1}, {"url": 1}, {"stale": -1}]
)
def test_record_counts_only_keep_classified_totals_for_the_current_plan(env, monkeypatch, counts):
    store, _ = env
    monkeypatch.setitem(PLAN, "routes", ["durability"])
    run = setup_board(
        store,
        [dict(id="durability", status="DONE", count=1)],
        **({} if counts is None else dict(record_counts=counts)),
    )
    capture(store, run)
    if counts in ({}, {"pinned": 1}, {"unknown": 1}):
        assert run["record_counts"] == counts
    else:
        assert "record_counts" not in run
    get = store.get
    monkeypatch.setattr(store, "get", lambda pk, sk: {} if pk == BOARD else get(pk, sk))
    previous = run.get("record_counts")
    capture(store, run)
    assert run.get("record_counts") == previous
    run["grant"] = "other"
    capture(store, run)
    assert "record_counts" not in run


def test_recorded_outcome_rejects_invalid_values():
    from pjt03.daily.route_outcomes import recorded_outcome

    assert recorded_outcome(dict(status="DONE", count=37, reason="=secret")) == dict(
        status="DONE", count=37, reason=""
    )
    assert recorded_outcome(dict(status="HELD", count=None, reason="COST_OVERRUN")) == dict(
        status="HELD", count=None, reason="COST_OVERRUN"
    )
    assert recorded_outcome(dict(status="PARTIAL", count=2, reason="=secret")) == dict(
        status="PARTIAL", count=2, reason="UNCONFIRMED"
    )
    unconfirmed = dict(status="PENDING", count=None, reason="UNCONFIRMED")
    for bad in (
        dict(status="DONE", count=True),
        dict(status="DONE", count=0),
        dict(status="EMPTY", count=1),
        dict(status="=secret", count=0),
        None,
        "invalid",
    ):
        assert recorded_outcome(bad) == unconfirmed
