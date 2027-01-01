"""Safety history predates the owner extension. Synthetic inputs and transports only."""

from dataclasses import replace
from datetime import date, timedelta

import pytest
from test_early_harvest import ir
from test_early_operations import isolated as isolated
from test_operations import env as env
from test_owner_window_extension import (
    _confirm_continuity,
    _make_extension_permit,
    _migrate_five_rows,
)
from test_window_shared_supply import VIRTUAL_DUE, _n_papers, _setup_window_shared

from pjt03.adapters import models
from pjt03.adapters.dynamo import Conflict, pack
from pjt03.common.clock import millis, utc
from pjt03.common.config import Hold
from pjt03.daily.calls import Calls
from pjt03.daily.policy import OWNER_EXTENSION_STOP, OWNER_STOP
from pjt03.operations import manual, owner_window, shared_io, shared_run
from pjt03.run_control.costs import SOL, Budget, Usage, owner_window_supply

DAY = OWNER_STOP.date().isoformat()
HISTORY = [
    dict(pk="PROBE_STOP", sk="openai", stopped=True),
    dict(pk="PROBE_PENDING", sk="PENDING#old", active="unresolved"),
    dict(pk="PROBE#" + VIRTUAL_DUE, sk="DEV_DRAFTS", events=["old"]),
    dict(pk="PROBE_DAY#" + DAY, sk="TOTAL", spent_micro_usd=100),
]


def setup(isolated, monkeypatch, *, history=(), deleted=False):
    _, clock, win, run = _setup_window_shared(
        isolated, monkeypatch, real_at=OWNER_STOP - timedelta(days=2)
    )
    before, _, _ = shared_run.session(run)
    if history:
        before.commit(*(dict(r) for r in history))
    ext = owner_window.extend_session(
        win, clock, "owner", extension_permit=_make_extension_permit(win)
    )
    _migrate_five_rows(win, ext)
    clock.at = OWNER_STOP
    if deleted:
        for r in history:
            win.client.delete_item(
                TableName=win.table, Key=pack(dict(pk=before.partition(r["pk"]), sk=r["sk"]))
            )
    run = manual.current(win, clock, "owner")
    owner_window.authorize_owner_send(run, until=OWNER_EXTENSION_STOP)
    store, sim, _ = shared_run.session(run)
    inputs = shared_io.Inputs(
        as_of=sim.now(),
        until=OWNER_EXTENSION_STOP,
        send_until=OWNER_EXTENSION_STOP,
        material_until=OWNER_EXTENSION_STOP,
        retention_until=OWNER_EXTENSION_STOP,
        newly_authorized=True,
        send=lambda *a: pytest.fail("unexpected transport"),
    )
    calls = _n_papers((store, sim), monkeypatch, 8)
    return run, store, sim, inputs, calls


@pytest.mark.parametrize("deleted", [False, True])
def test_before_extension_history_cannot_be_forgotten(isolated, monkeypatch, deleted):
    run, store, _, inputs, calls = setup(isolated, monkeypatch, history=HISTORY, deleted=deleted)
    assert all(not store.get(r["pk"], r["sk"]) for r in HISTORY)
    shared_run.execute(run, inputs=inputs)
    attempts = list(store.query("PROBE#" + VIRTUAL_DUE, "TRY#"))
    assert (len(attempts), calls.count("select"), calls.count("article")) == (0, 0, 0)
    assert not calls
    assert not store.get("PROBE_DAY#" + DAY, "TOTAL")
    assert not list(store.query("PROBE_PENDING", ""))


def reserve(store, sim, event="e" * 64):
    return Budget(store, store.run.permit.limit, 8192, 16384).reserve(
        date.fromisoformat(VIRTUAL_DUE),
        sim.now(),
        event,
        "article",
        "f" * 64,
        route=SOL,
        simulated=False,
        repair_phase="initial",
    )


def test_attestation_must_match_and_expire(isolated, monkeypatch):
    run, store, sim, inputs, _ = setup(isolated, monkeypatch)
    args = dict(cost_day=DAY, costs=True, stops=True, pending=True, replay=True, drafts=True)
    for field in args:
        with pytest.raises(Hold, match="PERMISSION_DENIED"):
            owner_window.confirm_owner_continuity(
                run, **(args | {field: "2027-01-02" if field == "cost_day" else 1})
            )
    with shared_io.isolated(store, sim, inputs):
        io = shared_io.rehearsal.get()
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            reserve(store, sim)
        _confirm_continuity(run)
        with pytest.raises(Conflict):
            _confirm_continuity(run)
        win = run.base
        (rec,) = win.query("CONTROL", owner_window._CONTINUITY)
        for key, bad in (
            ("owner", "a" * 64),
            ("run_id", "a" * 32),
            ("session_seal", "other"),
            ("extension_grant", "b" * 64),
            ("base_grant", "different"),
            ("cost_day", "2027-01-02"),
            ("manual_day", "2026-12-21"),
            ("revision", True),
            ("expires_at", rec["expires_at"] + 1),
            ("scope", "wrong"),
            ("extra", True),
        ):
            win.client.put_item(
                TableName=win.table, Item=pack(dict(rec, pk=win.partition("CONTROL"), **{key: bad}))
            )
            with pytest.raises(Hold, match="PERMISSION_CHANGED"):
                io.send(SOL, {})
            with pytest.raises(Hold, match="PERMISSION_CHANGED"):
                reserve(store, sim)
        win.client.put_item(TableName=win.table, Item=pack(dict(rec, pk=win.partition("CONTROL"))))
        run.clock.at = OWNER_STOP + timedelta(days=1) - timedelta(milliseconds=1)
        io.check_send()
        run.clock.at += timedelta(milliseconds=1)
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            io.send(SOL, {})
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            reserve(store, sim)
        assert not list(store.query("PROBE#" + VIRTUAL_DUE, "TRY#"))
        assert not store.get("PROBE_DAY#" + DAY, "TOTAL")


def test_existing_safety_rows_never_replaced(isolated, monkeypatch):
    run, store, sim, inputs, _ = setup(isolated, monkeypatch, history=HISTORY)
    _confirm_continuity(run)
    for row in HISTORY:
        pk, sk = row["pk"], row["sk"]
        assert not store.get(pk, sk)
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            store.commit(dict(pk=pk, sk=sk))
        fresh, _, _ = shared_run.session(run)
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            fresh.commit(dict(pk=pk, sk=sk, revision=1))
        item = run.base.client.get_item(
            TableName=store.table, Key=pack(dict(pk=store.partition(pk), sk=sk))
        )["Item"]
        assert item == pack(
            dict(row, pk=store.partition(pk), revision=1, expires_at=int(OWNER_STOP.timestamp()))
        )
    with shared_io.isolated(store, sim, inputs):
        io = shared_io.rehearsal.get()
        with pytest.raises(Hold, match="ROUTE_BLOCKED"):
            io.send(SOL, {})
        with pytest.raises(Hold, match="ROUTE_BLOCKED"):
            reserve(store, sim)


@pytest.mark.parametrize("scope", ["openai", "dev_openai"])
def test_live_stop_still_blocks_after_confirmation(isolated, monkeypatch, scope):
    run, store, sim, inputs, calls = setup(isolated, monkeypatch)
    _confirm_continuity(run)
    store.commit(dict(pk="PROBE_STOP", sk=scope, stopped=True))
    shared_run.execute(run, inputs=inputs)
    assert not calls and not list(store.query("PROBE#" + VIRTUAL_DUE, "TRY#"))
    with shared_io.isolated(store, sim, inputs):
        io = shared_io.rehearsal.get()
        with pytest.raises(Hold, match="ROUTE_BLOCKED"):
            io.send(SOL, {})


def test_confirmation_lost_after_reserving_cancels_before_send(isolated, monkeypatch):
    run, store, _, inputs, calls = setup(isolated, monkeypatch)
    _confirm_continuity(run)
    win = run.base
    (rec,) = win.query("CONTROL", owner_window._CONTINUITY)
    original = Budget.reserve

    def revoke(self, *args, **kwargs):
        ticket = original(self, *args, **kwargs)
        win.client.delete_item(
            TableName=win.table, Key=pack(dict(pk=win.partition("CONTROL"), sk=rec["sk"]))
        )
        return ticket

    monkeypatch.setattr(Budget, "reserve", revoke)
    shared_run.execute(run, inputs=inputs)
    (attempt,) = store.query("PROBE#" + VIRTUAL_DUE, "TRY#")
    assert not calls and attempt["outcome"] == "CANCELLED"
    total = store.get("PROBE_DAY#" + DAY, "TOTAL")
    assert total["reserved_micro_usd"] == total["spent_micro_usd"] == 0


def test_confirmed_supply_preserves_pending_and_no_resend(isolated, monkeypatch):
    run, store, sim, inputs, calls = setup(isolated, monkeypatch)
    _confirm_continuity(run)
    shared_run.execute(run, inputs=inputs)
    assert calls.count("select") == calls.count("article") == 8
    assert len(list(store.query("NEWS", ""))) == 8
    with (
        shared_io.isolated(store, sim, inputs),
        owner_window_supply(store, date.fromisoformat(VIRTUAL_DUE), phase="initial"),
    ):
        ticket = reserve(store, sim)
        with pytest.raises(Hold, match="OUTCOME_UNKNOWN"):
            reserve(store, sim)
        budget = Budget(store, run.permit.limit, 8192, 16384)
        budget.settle(
            ticket, sim.now(), "DONE", usage=Usage(300, 150, 5, 0, 0), output_hash="o" * 64
        )
        with pytest.raises(Hold, match="ALREADY_SETTLED"):
            reserve(store, sim)


def test_extension_does_not_extend_earlier_safety_ttl(isolated, monkeypatch):
    _, clock, win, run = _setup_window_shared(
        isolated, monkeypatch, real_at=OWNER_STOP - timedelta(days=2)
    )
    before, _, _ = shared_run.session(run)
    before.commit(dict(HISTORY[0]))
    ext = owner_window.extend_session(
        win, clock, "owner", extension_permit=_make_extension_permit(win)
    )
    _migrate_five_rows(win, ext)
    store, _, _ = shared_run.session(manual.current(win, clock, "owner"))
    key = ("PROBE_STOP", "openai")
    old = store.get(*key)
    store.commit(old)
    assert store.get(*key)["stopped"]
    clock.at = OWNER_STOP
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        store.commit(old)
    assert not store.get(*key)


def test_send_margin_per_input_and_after_continuity_check(isolated, monkeypatch):
    run, store, sim, inputs, _ = setup(isolated, monkeypatch)
    _confirm_continuity(run)
    end = OWNER_STOP + timedelta(seconds=191)
    for field in ("until", "send_until", "material_until", "retention_until"):
        io = shared_io.Transport(store, sim, replace(inputs, **{field: end}))
        run.clock.at = end - timedelta(seconds=190, milliseconds=1)
        assert io.send_deadline() == utc(end)
        io.check_send()
        run.clock.advance(0.001)
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            io.check_send()
        io.check_material()
        assert io.retention_deadline() == utc(
            OWNER_EXTENSION_STOP if field == "send_until" else end
        )

    original = owner_window.check_owner_continuity

    def slow_check(store, now):
        original(store, now)
        run.clock.advance(0.001)

    monkeypatch.setattr(owner_window, "check_owner_continuity", slow_check)
    run.clock.at -= timedelta(milliseconds=1)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        io.check_send()


@pytest.mark.parametrize("step", ["before", "commit", "wire"])
def test_source_deadline_follows_reservation(isolated, monkeypatch, step):
    run, store, _, inputs, calls = setup(isolated, monkeypatch)
    _confirm_continuity(run)
    end = OWNER_STOP + timedelta(seconds=190, milliseconds=int(step != "before"))
    original = Calls.__call__
    reached = []

    def limited(self, event, *args, **kwargs):
        story = event.lead
        source = replace(story.source, expires_at=millis(end))
        reached.append("before")
        return original(
            self, replace(event, stories=(replace(story, source=source),)), *args, **kwargs
        )

    monkeypatch.setattr(Calls, "__call__", limited)
    reserve_original = Budget.reserve

    def delayed_reserve(self, *args, **kwargs):
        reached.append("commit")
        if step == "commit":
            run.clock.advance(0.001)
        return reserve_original(self, *args, **kwargs)

    def delayed_send(route, *args, **kwargs):
        reached.append("wire")
        run.clock.advance(0.001)
        return shared_io.rehearsal.get().send(route, {})

    monkeypatch.setattr(Budget, "reserve", delayed_reserve)
    monkeypatch.setattr(models, "send_once", delayed_send)
    shared_run.execute(run, inputs=inputs)
    assert step in reached and not calls
    pk = "PROBE#" + VIRTUAL_DUE
    attempts = list(store.query(pk, "TRY#"))
    total = store.get("PROBE_DAY#" + DAY, "TOTAL")
    if step == "wire":
        (attempt,) = attempts
        (record,) = store.query(pk, "RUN#")
        assert attempt["outcome"] == "CANCELLED" and record["status"] == "STOPPED"
        assert total["reserved_micro_usd"] == total["spent_micro_usd"] == 0
    else:
        assert not attempts and not total


@pytest.mark.parametrize("failure", ["refused", "timeout", "sleep", "wall_adjusted"])
def test_callback_failure_keeps_unknown_reservation(isolated, monkeypatch, failure):
    send_once = models.send_once
    run, store, _, inputs, calls = setup(isolated, monkeypatch)
    _confirm_continuity(run)
    monkeypatch.setattr(models, "send_once", send_once)

    def callback(route, payload):
        calls.append("started")
        if failure == "sleep":
            run.clock.at += timedelta(seconds=130.001)
        else:
            run.clock.advance(130.001)
            if failure == "wall_adjusted":
                run.clock.at -= timedelta(seconds=1)
        if failure == "refused":
            raise shared_io.SendRefused("PERMISSION_CHANGED")
        return models.WireReply(200, {"text": "{}"})

    shared_run.execute(
        run, inputs=replace(inputs, send=callback, send_until=OWNER_STOP + timedelta(seconds=200))
    )
    (attempt,) = store.query("PROBE#" + VIRTUAL_DUE, "TRY#")
    assert calls == ["started"] and attempt["status"] == "UNKNOWN"
    assert store.get("PROBE_DAY#" + DAY, "TOTAL")["reserved_micro_usd"] > 0


def test_settlement_after_send_cutoff(isolated, monkeypatch):
    run, store, sim, inputs, _ = setup(isolated, monkeypatch)
    _confirm_continuity(run)

    def callback(route, payload):
        run.clock.advance(130)
        return models.WireReply(200, {})

    inputs = replace(inputs, send=callback, send_until=OWNER_STOP + timedelta(seconds=191))
    with (
        shared_io.isolated(store, sim, inputs),
        owner_window_supply(store, date.fromisoformat(VIRTUAL_DUE), phase="initial"),
    ):
        ticket = reserve(store, sim)
        io = shared_io.rehearsal.get()
        assert io.send(SOL, {}).status == 200
        with pytest.raises(Hold):
            io.check_send()
        run.clock.advance(62)
        Budget(store, run.permit.limit, 8192, 16384).settle(
            ticket, sim.now(), "DONE", usage=Usage(300, 150, 5, 0, 0), output_hash="o" * 64
        )
        assert store.get(ticket.pk, ticket.sk)["outcome"] == "DONE"
        assert store.get("PROBE_DAY#" + DAY, "TOTAL")["reserved_micro_usd"] == 0


def test_discovery_history_is_scoped_and_rechecks_stop(isolated, monkeypatch):
    from test_operations import call

    from pjt03.common.config import digest, encoded

    run, _, _, _, _ = setup(isolated, monkeypatch)
    for _ in range(3):
        shared_run.advance(run, run.day + timedelta(days=1))
        run = manual.current(run.base, run.clock, "owner")
    store, _, permit = shared_run.session(run)
    plan = store.get("SETUP", "READY")["discovery_plan"]
    night = dict(pk="NIGHT", grant=permit.grant, route_plan=digest(encoded(plan)))
    day, newer = str(manual.START), VIRTUAL_DUE
    store.commit(dict(night, sk=day, discovery_progress=dict(day=day)))
    shadow = dict(night, sk=newer, discovery_progress=dict(day=newer))
    isolated[0].commit(shadow)

    def put(target, row, **changes):
        item = pack(dict(row, pk=target.partition(row["pk"]), **changes))
        target.client.put_item(TableName=target.table, Item=item)

    put(store, shadow, expires_at=int(OWNER_STOP.timestamp()))
    query = store.client.query
    requests = []

    def observe(**kw):
        result = query(**kw)
        if kw["ExpressionAttributeValues"][":pk"]["S"] == store.partition("NIGHT"):
            requests.append(kw)
            if len(requests) == 2:
                ready = run.base.get("SETUP", "READY")
                put(run.base, ready, paused=True, revision=ready["revision"] + 1)
        return result

    monkeypatch.setattr(store.client, "query", observe)
    assert call(isolated, "admin/discovery")["progress"]["day"] == day
    assert len(requests) == 1
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        call(isolated, "admin/discovery")
    assert len(requests) == 2


@pytest.mark.parametrize("failure", [False, True])
def test_confirmed_run_sends_every_stage_through_the_transport(isolated, monkeypatch, failure):
    """Real credential and wire guards, with only the operator's callback replaced."""
    from test_operations import mock_services
    from test_six_articles import script

    from pjt03.operations import runtime

    send, decode, credential = models.send_once, models.decode_reply, runtime.credential
    run, store, sim, inputs, _ = setup(isolated, monkeypatch)
    _confirm_continuity(run)
    calls = mock_services((store, sim), monkeypatch, lambda at, **kw: ir(at=at, **kw))
    monkeypatch.setattr("pjt03.daily.policy.NEW_ARTICLE_FORMAT", "six")
    script(monkeypatch, calls)
    scripted = models.send_once
    wire, replies = [], []

    def callback(route, payload):
        wire.append(route)
        if failure:
            return models.WireReply(429, {}, "rate_limit_exceeded")
        return replies.pop()

    def through_transport(route, prompt, data, *args, **kwargs):
        assert kwargs["api_key"] == "isolated-transport"
        fixture = dict(kwargs, api_key="fixture-" + route.provider)
        replies.append(scripted(route, prompt, data, *args, **fixture))
        return send(route, prompt, data, *args, **kwargs)

    monkeypatch.setattr(models, "send_once", through_transport)
    monkeypatch.setattr(runtime, "credential", credential)
    if failure:
        monkeypatch.setattr(models, "decode_reply", decode)
    shared_run.execute(run, inputs=replace(inputs, send=callback))
    attempts = list(store.query("PROBE#" + VIRTUAL_DUE, "TRY#"))
    total = store.get("PROBE_DAY#" + DAY, "TOTAL")
    assert total["reserved_micro_usd"] == 0
    if failure:
        # A definite refusal costs nothing, and is not repeated in the same pass.
        assert len(wire) == 1 and total["spent_micro_usd"] == 0
        assert [a["outcome"] for a in attempts] == ["TEMPORARY_FAILURE"]
        assert not list(store.query("NEWS", ""))
        return
    assert [c for c in calls if c != "rss"] == ["select", "article", "check"] and len(wire) == 3
    assert total["spent_micro_usd"] == sum(a["actual_micro_usd"] for a in attempts) > 0
    (row,) = store.query("NEWS", "")
    assert row["state"] == "READY"
