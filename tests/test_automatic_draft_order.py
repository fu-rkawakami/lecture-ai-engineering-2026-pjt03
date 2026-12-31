"""Only production-like owner editions may change the drafting order of exact ties."""

from dataclasses import replace
from datetime import date
from types import SimpleNamespace

import pytest
from test_early_operations import isolated as isolated
from test_operations import env as env
from test_paper_pilot import AT, SAMPLE, manifest, papers

from pjt03.common.clock import millis
from pjt03.daily.calls import Pause
from pjt03.daily.desk import Desk, minute
from pjt03.daily.jobs import _product_preference
from pjt03.editorial import paper_pilot as pilot
from pjt03.operations import runtime

DUE = date(2026, 12, 24)


def handler(**rights):
    return SimpleNamespace(rights=rights)


def edition(isolated):
    store, clock = isolated
    clock.at = minute(DUE.replace(day=23), 18, 3)
    desk = Desk(store, clock, runtime.active(store, clock.at))
    run = dict(pk="NIGHT", sk=str(DUE), until=millis(clock.at) + 60000, grant=desk.permit.grant)
    store.commit(run)
    return desk, run


def test_preference_frozen_across_restart_and_never_granted_to_assisted_work(isolated):
    desk, run = edition(isolated)
    calls = {
        "manual": handler(),
        "replay": handler(rule_id="ok", replay_id="id"),
        "a": handler(record_grant="test"),
        "b": handler(rule_id="ok"),
        "c": handler(rule_id="ok"),
    }
    assert _product_preference(desk, DUE.replace(day=23), run, calls) is None
    assert _product_preference(desk, DUE.replace(day=28), run, calls) is None
    prefer = _product_preference(desk, DUE, run, calls)
    assert prefer(["manual", "replay", "paper", "b", "a", "c"]) == {"a", "b"}
    again = desk.store.get("NIGHT", str(DUE))
    assert again["preferred_products"] == ["b", "a"]
    del calls["b"]
    assert _product_preference(desk, DUE, again, calls)(["c", "a", "paper"]) == {"a"}


def test_no_checkpoint_after_slice(isolated):
    desk, run = edition(isolated)
    run["until"] = millis(desk.now())
    with pytest.raises(Pause):
        _product_preference(desk, DUE, run, {"a": handler(rule_id="ok")})(["a"])
    assert "preferred_products" not in desk.store.get("NIGHT", str(DUE))


@pytest.mark.parametrize("override", [None, "strength", "deadline", "multi"])
def test_priority_preserves_higher_groups_and_keeps_failed_checks_held(
    isolated, monkeypatch, override
):
    desk, run = edition(isolated)
    batch = pilot.load_batch(papers(), manifest(papers()))
    # Three papers sort before three automatic releases by URL at equal timestamps.
    events = sorted(batch, key=lambda e: e.lead.url)[:6]
    if override == "multi":
        events[0] = replace(events[0], routes=("web_search", "hf_hub"))
    products = {e.event_id: handler(rule_id="ok") for e in events[3:]}
    labels = [e.event_id for e in events]
    check = pilot.checked_selection

    def selected(event, output, *, single):
        sel = check(event, output, single=single)
        if override == "strength" and event.event_id in products:
            return replace(sel, strength="中")
        if override == "deadline" and event == events[0]:
            return replace(sel, deadline=millis(AT) + 1000)
        return sel

    monkeypatch.setattr(pilot, "checked_selection", selected)
    attempted = []

    def invoke(event, stage, **kwargs):
        if stage == "select":
            return SAMPLE["responses"][stage]
        assert stage == "article"
        attempted.append(labels.index(event.event_id))
        raise pilot.Hold("INVALID_OUTPUT")

    def run_once(prefer=None):
        attempted.clear()
        rows = pilot.edit_events(
            reversed(events), "fixture", AT, invoke, refill=True, prefer_tied=prefer
        )
        assert all(r["status"] == "HELD" for r in rows)
        return attempted.copy()

    assert run_once() == list(range(6))
    expected = {
        None: [3, 4, 0, 1, 2, 5],
        "strength": list(range(6)),
        "deadline": [0, 3, 4, 1, 2, 5],
        "multi": [0, 3, 4, 1, 2, 5],
    }
    assert run_once(_product_preference(desk, DUE, run, products)) == expected[override]


def test_budgeted_supply_prioritizes_only_three_automatic_products(isolated):
    desk, _ = edition(isolated)
    day = DUE.replace(day=25)
    run = dict(pk="NIGHT", sk=str(day), until=millis(desk.now()) + 60_000, grant=desk.permit.grant)
    desk.store.commit(run)
    calls = {key: handler(rule_id="allowed") for key in "abcd"}
    prefer = _product_preference(desk, day, run, calls)
    assert prefer(["paper", "b", "a", "d", "c"]) == {"b", "a", "d"}
    del calls["d"]
    assert _product_preference(desk, day, run, calls)(["c", "a", "b"]) == {"a", "b"}
