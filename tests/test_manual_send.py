"""Every send is checked in real time. Synthetic inputs and transports only."""

from dataclasses import replace
from datetime import date, datetime, timedelta

import pytest
from manual_case import current, inputs
from test_early_harvest import ir
from test_early_operations import isolated as isolated
from test_operations import env as env
from test_window_shared_supply import VIRTUAL_DUE, VIRTUAL_START, _n_papers, _setup_window_shared

from pjt03.adapters import models
from pjt03.adapters.dynamo import pack
from pjt03.common.clock import JST, millis
from pjt03.common.config import Hold
from pjt03.daily.calls import Calls
from pjt03.operations import manual, shared_io, shared_run
from pjt03.run_control.costs import SOL, Budget, Usage, owner_window_supply

REAL = datetime(2027, 1, 6, 12, tzinfo=JST)
DAY = "2027-01-06"


def setup(isolated, monkeypatch):
    _, _, _, run = _setup_window_shared(isolated, monkeypatch, real_at=REAL)
    store, sim, _ = shared_run.session(run)
    calls = _n_papers((store, sim), monkeypatch, 8)
    return run, store, sim, inputs(run), calls


def reserve(store, sim, event="e" * 64):
    return Budget(store, store.run.permit.limit, 8192, 16384).reserve(
        date.fromisoformat(VIRTUAL_DUE),
        sim.now(),
        event,
        "article",
        "f" * 64,
        route=SOL,
        simulated=False,
        budget_purpose="manual",
        repair_phase="initial",
    )


@pytest.mark.parametrize("scope", ["openai", "dev_openai"])
def test_a_saved_provider_stop_blocks_every_send(isolated, monkeypatch, scope):
    run, store, sim, batch, calls = setup(isolated, monkeypatch)
    store.commit(dict(pk="PROBE_STOP", sk=scope, stopped=True))
    shared_run.execute(run, inputs=batch)
    assert not calls and not list(store.query("PROBE#" + VIRTUAL_DUE, "TRY#"))
    with shared_io.isolated(store, sim, batch):
        io = shared_io.rehearsal.get()
        with pytest.raises(Hold, match="ROUTE_BLOCKED"):
            io.send(SOL, {})


def test_pending_and_finished_requests_are_never_sent_again(isolated, monkeypatch):
    run, store, sim, batch, calls = setup(isolated, monkeypatch)
    shared_run.execute(run, inputs=batch)
    assert calls.count("select") == calls.count("article") == 8
    assert len(list(store.query("NEWS", ""))) == 8
    with (
        shared_io.isolated(store, sim, batch),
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


def test_send_needs_permission_and_room_to_settle(isolated, monkeypatch):
    run, store, sim, batch, _ = setup(isolated, monkeypatch)
    for missing in ("send", "send_until"):
        io = shared_io.Transport(store, sim, replace(batch, **{missing: None}))
        for use in (io.check_send, lambda io=io: io.send(SOL, {})):
            with pytest.raises(Hold, match="PERMISSION_DENIED"):
                use()
    end = REAL + timedelta(seconds=191)
    for field in ("until", "send_until", "material_until", "retention_until", "source"):
        changes = {} if field == "source" else {field: end}
        source = end if field == "source" else None
        io = shared_io.Transport(store, sim, replace(batch, **changes), source)
        run.clock.at = end - timedelta(seconds=190, milliseconds=1)
        io.check_send()
        run.clock.advance(0.001)
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            io.check_send()
        io.check_material()

    original = store.check_openai_stops

    def slow_check(at):
        original(at)
        run.clock.advance(0.001)

    monkeypatch.setattr(store, "check_openai_stops", slow_check)
    run.clock.at -= timedelta(milliseconds=1)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        io.check_send()


@pytest.mark.parametrize("step", ["before", "commit", "wire"])
def test_source_deadline_follows_reservation(isolated, monkeypatch, step):
    run, store, _, batch, calls = setup(isolated, monkeypatch)
    end = REAL + timedelta(seconds=190, milliseconds=int(step != "before"))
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
    shared_run.execute(run, inputs=batch)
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
    run, store, _, batch, calls = setup(isolated, monkeypatch)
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
        run, inputs=replace(batch, send=callback, send_until=REAL + timedelta(seconds=200))
    )
    (attempt,) = store.query("PROBE#" + VIRTUAL_DUE, "TRY#")
    assert calls == ["started"] and attempt["status"] == "UNKNOWN"
    assert store.get("PROBE_DAY#" + DAY, "TOTAL")["reserved_micro_usd"] > 0


def test_settlement_after_send_cutoff(isolated, monkeypatch):
    run, store, sim, batch, _ = setup(isolated, monkeypatch)

    def callback(route, payload):
        run.clock.advance(130)
        return models.WireReply(200, {})

    batch = replace(batch, send=callback, send_until=REAL + timedelta(seconds=191))
    with (
        shared_io.isolated(store, sim, batch),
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
    shared_run.advance(run, run.day + timedelta(days=3))
    run = current(isolated)
    store, _, permit = shared_run.session(run)
    plan = store.get("SETUP", "READY")["discovery_plan"]
    night = dict(pk="NIGHT", grant=permit.grant, route_plan=digest(encoded(plan)))
    day, newer = str(VIRTUAL_START), VIRTUAL_DUE
    store.commit(dict(night, sk=day, discovery_progress=dict(day=day)))
    shadow = dict(night, sk=newer, discovery_progress=dict(day=newer))
    isolated[0].commit(shadow)

    def put(target, row, **changes):
        item = pack(dict(row, pk=target.partition(row["pk"]), **changes))
        target.client.put_item(TableName=target.table, Item=item)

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
def test_every_stage_goes_through_the_transport(isolated, monkeypatch, failure):
    """Real credential and wire guards, with only the operator's callback replaced."""
    from test_operations import mock_services
    from test_six_articles import script

    from pjt03.operations import runtime

    send, decode, credential = models.send_once, models.decode_reply, runtime.credential
    run, store, sim, batch, _ = setup(isolated, monkeypatch)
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
    shared_run.execute(run, inputs=replace(batch, send=callback))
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


def test_stop_while_sending_keeps_the_reservation_and_never_resends(isolated, monkeypatch):
    send_once = models.send_once
    run, store, _, batch, calls = setup(isolated, monkeypatch)
    monkeypatch.setattr(models, "send_once", send_once)

    def reply(route, payload):
        return models.WireReply(200, {"text": "{}"})

    def callback(route, payload):
        calls.append("started")
        manual.switch(run.base, run.clock, "owner", run.marker["run_id"], enabled=False)
        return models.WireReply(200, {"text": "{}"})

    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        shared_run.execute(run, inputs=replace(batch, send=callback))
    assert calls == ["started"]
    total = isolated[0].get("PROBE_DAY#" + DAY, "TOTAL")
    assert total["reserved_micro_usd"] > 0 == total["spent_micro_usd"]
    manual.switch(run.base, run.clock, "owner", run.marker["run_id"], enabled=True)
    run = current(isolated)
    (attempt,) = shared_run.session(run)[0].query("PROBE#" + VIRTUAL_DUE, "TRY#")
    assert attempt["status"] == "RESERVED"
    first = attempt["event_id"]
    shared_run.move(run, run_at(run) + timedelta(minutes=15))
    run = current(isolated)
    shared_run.execute(run, inputs=replace(batch, as_of=run_at(run), send=reply))
    attempts = [
        a
        for a in shared_run.Scoped(run).query("PROBE#" + VIRTUAL_DUE, "TRY#")
        if a["event_id"] == first
    ]
    assert len(attempts) == 1


def run_at(run):
    return shared_run.session(run)[1].now()


def test_only_the_collected_text_can_be_sent(isolated, monkeypatch):
    run, store, _, batch, calls = setup(isolated, monkeypatch)
    original = Calls.__call__

    def altered(self, event, *args, **kwargs):
        story = replace(event.lead, facts=("別の要旨",))
        return original(self, replace(event, stories=(story,)), *args, **kwargs)

    monkeypatch.setattr(Calls, "__call__", altered)
    monkeypatch.setattr(Calls, "validate", lambda *a: None)  # Leave only the last check.
    shared_run.execute(run, inputs=batch)
    assert set(calls) <= {"rss"} and not store.get("PROBE_DAY#" + DAY, "TOTAL")
    assert {r["reason"] for r in store.query("REVIEW", "")} == {"PERMISSION_CHANGED"}


@pytest.mark.parametrize("resolved", [False, True])
def test_settlement_outlives_the_text(isolated, monkeypatch, resolved):
    """An unresolved attempt stays after every text has expired, and can still be closed."""
    run, store, sim, batch, _ = setup(isolated, monkeypatch)
    with (
        shared_io.isolated(store, sim, batch),
        owner_window_supply(store, date.fromisoformat(VIRTUAL_DUE), phase="initial"),
    ):
        ticket = reserve(store, sim)
        budget = Budget(store, run.permit.limit, 8192, 16384)
        if resolved:
            budget.settle(ticket, sim.now(), "UNKNOWN", reason="TIMEOUT")
    run.clock.advance(90 * 86400)
    store, sim, permit = shared_run.session(current(isolated))
    (pending,) = [r for r in store.query("PROBE_PENDING", "") if r.get("active")]
    assert pending["active"] == ticket.key
    budget = Budget(store, permit.limit, 8192, 16384)
    if resolved:
        proof = dict(pk="RESOLUTION", sk="RES#1", action="no_charge", evidence="log")
        assert budget.settle(ticket, sim.now(), "CANCELLED", resolution=proof) == 0
    else:
        usage = Usage(300, 150, 5, 0, 0)
        assert budget.settle(ticket, sim.now(), "DONE", usage=usage, output_hash="o" * 64)
    total = store.get("PROBE_DAY#" + DAY, "TOTAL")
    assert total["reserved_micro_usd"] == 0
    assert not store.get(pending["pk"], pending["sk"]).get("active")


def test_a_bulletin_past_its_real_end_cannot_reserve(isolated, monkeypatch):
    from unittest.mock import Mock

    from test_bulletin_updates import DAY as BULLETIN_DAY
    from test_bulletin_updates import NOW, rss

    from pjt03.daily.desk import Desk
    from pjt03.operations import bulletin_updates, discovery, releases

    run, _, _, _, _ = setup(isolated, monkeypatch)
    run.base.commit(dict(run.marker, day=str(NOW.date()), manual_now=NOW.isoformat()))
    run = current(isolated)
    store, sim, permit = shared_run.session(run)
    binding = store.get("SETUP", "READY")
    bulletin_updates.register(
        binding, "workers", sim.now() - timedelta(seconds=2), checked=True, owner_approved=True
    )
    store.commit(binding)
    journal = discovery._journal(store, sim, BULLETIN_DAY, permit, binding["discovery_plan"])
    journal.runs.get = Mock(return_value=rss())
    with shared_io.isolated(store, sim, None):
        (event,), senders, _ = bulletin_updates.collect(
            Desk(store, sim, permit), BULLETIN_DAY, journal, []
        )
    sender = senders[event.event_id]
    monkeypatch.setattr(Budget, "reserve", lambda *a, **k: pytest.fail("no cost reservation"))
    run.clock.at = datetime.fromtimestamp(sender.rights["until"] / 1000, JST)
    with shared_io.isolated(store, sim, inputs(run)):
        binding = store.get("SETUP", "READY")
        assert releases.allowed(binding, sender.rights, sim.now())
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            sender(event, "select")


@pytest.mark.parametrize(
    "scope,reason", [("openai", "BILLING_BLOCKED"), ("dev_openai", "ROUTE_BLOCKED")]
)
def test_restart_refuses_unresolved_provider_stop_and_ignores_december(
    isolated, monkeypatch, scope, reason
):
    from manual_case import begin

    from pjt03.operations.owner_window import Window
    from pjt03.reader.contract import ApiError

    run, store, sim, _, _ = setup(isolated, monkeypatch)
    # Seed an unresolved stop, a blocked discovery stop (no clear mechanism), and an attempt row.
    store.commit(
        dict(pk="PROBE_STOP", sk=scope, stopped=True, reason=reason),
        dict(pk="DISCOVERY_STOP", sk="official", blocked=True),
        dict(pk="PROBE#" + VIRTUAL_DUE, sk="TRY#old#1", status="SETTLED"),
    )
    # Stop run A, then try restarting with a new run ID.
    rev = run.marker["revision"]
    manual.switch(run.base, run.clock, "owner", run.marker["run_id"], enabled=False)
    with pytest.raises(ApiError) as exc:
        begin(isolated, monkeypatch, run_id="c" * 32, day=run.day, replace=rev)
    assert exc.value.status == 409
    # Explicitly clear run A's stop, and seed an unrelated December unprefixed stop.
    base = manual.plain(run.base)
    stop_row = base.get(run.base.prefix + "PROBE_STOP", scope)
    base.commit(dict(stop_row, stopped=False, reason=""))
    base.commit(dict(pk="PROBE_STOP", sk="openai", stopped=True, reason="BILLING_BLOCKED"))
    # Restart now succeeds with a fresh run ID; old December stop is ignored and attempt rows are NOT carried over.
    new_run = begin(isolated, monkeypatch, run_id="d" * 32, day=run.day, replace=rev)
    new_store, _, _ = shared_run.session(new_run)
    assert not list(new_store.query("PROBE#" + VIRTUAL_DUE, "TRY#"))
    assert not list(new_store.query("PROBE_STOP", ""))
    assert isinstance(new_run.base, Window)


def test_restart_refuses_active_pending_after_stop_during_send_and_date_change(
    isolated, monkeypatch
):
    from manual_case import begin

    from pjt03.daily.recovery import resolve
    from pjt03.operations import runtime
    from pjt03.operations.owner_window import Window
    from pjt03.reader.contract import ApiError
    from pjt03.run_control.policy import LEASE_MS

    real_credential = runtime.credential
    real_send_once = models.send_once
    run, store, sim, batch, calls = setup(isolated, monkeypatch)
    monkeypatch.setattr(runtime, "credential", real_credential)
    monkeypatch.setattr(models, "send_once", real_send_once)
    stop_error = []

    def stop_during_send(route, payload):
        # Stop the run mid-send, then return an auth error so settlement cannot write PROBE_STOP.
        manual.switch(run.base, run.clock, "owner", run.marker["run_id"], enabled=False)
        return models.WireReply(401, dict(code="invalid_api_key"))

    try:
        shared_run.execute(run, inputs=inputs(run, send=stop_during_send))
    except Hold as exc:
        stop_error.append(exc.reason)
    # Use plain store to inspect the paused run's ledger directly.
    base = manual.plain(run.base)
    pending = list(base.query(run.base.prefix + "PROBE_PENDING", ""))
    assert any(row.get("active") for row in pending)
    rev = manual.current(*isolated, "owner", stopped=True).marker["revision"]
    # 1. Restart must be rejected with 409 while PROBE_PENDING remains active.
    with pytest.raises(ApiError) as exc:
        begin(isolated, monkeypatch, run_id="c" * 32, day=run.day, replace=rev)
    assert exc.value.status == 409
    # 2. Advancing the real date while unresolved must still reject restart with 409.
    isolated[1].at += timedelta(days=5)
    with pytest.raises(ApiError) as exc2:
        begin(isolated, monkeypatch, run_id="e" * 32, day=isolated[1].at.date(), replace=rev)
    assert exc2.value.status == 409
    # 3. After resolving via the existing explicit recovery path, restart succeeds.
    (attempt,) = list(base.query(run.base.prefix + "PROBE#" + VIRTUAL_DUE, "TRY#"))
    manual.switch(run.base, run.clock, "owner", run.marker["run_id"], enabled=True)
    active_run = current(isolated)
    active_store, active_sim, _ = shared_run.session(active_run)
    isolated[1].advance(LEASE_MS / 1000)
    shared_run.move(active_run, active_sim.now() + timedelta(milliseconds=LEASE_MS))
    active_run = current(isolated)
    active_store, active_sim, _ = shared_run.session(active_run)
    with shared_io.isolated(active_store, active_sim, None):
        resolve(
            active_store,
            active_sim.now(),
            dict(
                action="no_charge",
                day=VIRTUAL_DUE,
                attempt=attempt["sk"],
                revision=attempt["revision"],
                evidence="a" * 64,
            ),
        )
    assert not any(r.get("active") for r in active_store.query("PROBE_PENDING", ""))
    manual.switch(
        active_run.base, active_run.clock, "owner", active_run.marker["run_id"], enabled=False
    )
    rev = manual.current(*isolated, "owner", stopped=True).marker["revision"]
    new_run = begin(isolated, monkeypatch, run_id="d" * 32, day=active_run.day, replace=rev)
    new_store, _, _ = shared_run.session(new_run)
    assert not list(new_store.query("PROBE#" + VIRTUAL_DUE, "TRY#"))
    assert not list(new_store.query("PROBE_PENDING", ""))
    assert isinstance(new_run.base, Window)
