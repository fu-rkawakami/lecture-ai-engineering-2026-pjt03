"""Owner cutover using only a synthetic local ledger, feed and transport."""

from dataclasses import replace
from datetime import timedelta

import pytest
from test_early_harvest import ir, issue
from test_early_operations import isolated as isolated
from test_operations import env as env
from test_owner_window_extension import (
    _confirm_continuity,
    _make_extension_permit,
    _migrate_five_rows,
)
from test_window_shared_supply import _setup_window_shared

from pjt03.adapters.dynamo import Store, pack
from pjt03.adapters.models import WireReply
from pjt03.common.config import Hold
from pjt03.daily import early
from pjt03.daily.calls import Calls, Pause
from pjt03.daily.desk import Desk, minute
from pjt03.daily.policy import OWNER_EXTENSION_STOP, OWNER_STOP
from pjt03.editorial.selection import LECTURES
from pjt03.operations import manual, owner_window, shared_io, shared_run
from pjt03.operations import owner_period as p
from pjt03.reader.contract import ApiError
from pjt03.run_control.costs import SOL, Budget

FIRST = manual.START + timedelta(days=1)
AT = minute(manual.START, 18, 3)


def current(run):
    return manual.current(run.base, run.clock, "owner")


@pytest.fixture
def old(isolated, monkeypatch):
    _, clock, win, run = _setup_window_shared(
        isolated,
        monkeypatch,
        real_at=OWNER_STOP - timedelta(days=2),
        start_time=minute(manual.START, 12),
    )
    store, _, _ = shared_run.session(run)
    store.commit(dict(pk="PROBE_STOP", sk="openai", stopped=True))
    ext = owner_window.extend_session(
        win, clock, "owner", extension_permit=_make_extension_permit(win)
    )
    _migrate_five_rows(win, ext)
    clock.at = OWNER_STOP
    win.client.delete_item(
        TableName=win.table, Key=pack(dict(pk=store.partition("PROBE_STOP"), sk="openai"))
    )
    run = current(run)
    owner_window.authorize_owner_send(run, until=OWNER_EXTENSION_STOP)
    return run


def prepare(run):
    p.prepare(run, first_day=FIRST, idle=True, settled=True)
    run = current(run)
    shared_run.move(run, AT)
    return current(run)


def inputs(*items, at=AT):
    end = OWNER_EXTENSION_STOP
    return shared_io.Inputs(
        as_of=at,
        until=end,
        material_until=end,
        retention_until=end,
        send_until=end,
        newly_authorized=True,
        feeds={early.URL: issue(*(items or [ir(at=at)]), at=at)},
    )


def approve(run, data):
    p.approve_papers(run, approval=data, unique_across_ledgers=True)


def start(run):
    p.start(run, period_id=run.marker["period"]["id"])


@pytest.mark.parametrize("index", range(5))
def test_all_extension_ttls(old, index):
    store, _, _ = shared_run.session(old)
    target, pk, sk = [
        (old.base, "SETUP", "READY"),
        (old.base, "CONTROL", "PERMISSION"),
        (store, "SETUP", "READY"),
        (store, "CONTROL", "PERMISSION"),
        (old.base, "SETUP", "OWNER_RUN"),
    ][index]
    db = store.client
    item = db.get_item(TableName=store.table, Key=pack(dict(pk=target.partition(pk), sk=sk)))[
        "Item"
    ]
    item["expires_at"] = {"N": str(int(OWNER_STOP.timestamp()))}
    db.put_item(TableName=store.table, Item=item)
    with pytest.raises((ApiError, Hold)):
        prepare(current(old))


def test_one_way(old):
    _confirm_continuity(old)
    legacy, _, _ = shared_run.session(old)
    owner_window.check_owner_continuity(legacy, old.clock.now())
    assert not list(Store.query(legacy, p.PK, "")) and not old.base.get(*p._LOCK)
    for field in ("idle", "settled"):
        with pytest.raises(Hold):
            p.prepare(old, **(dict(first_day=FIRST, idle=True, settled=True) | {field: False}))
    with pytest.raises(Hold):
        p.prepare(old, first_day=manual.START, idle=True, settled=True)
    run = prepare(old)
    with pytest.raises(ApiError):
        shared_run.session(old)
    with pytest.raises(Hold):
        owner_window.check_owner_continuity(legacy, old.clock.now())
    with pytest.raises(Hold):
        prepare(run)
    with pytest.raises(Hold):
        _confirm_continuity(run)
    with pytest.raises(Hold):
        shared_run.execute(run, inputs=inputs())
    store, clock, _ = shared_run.session(run)
    with pytest.raises(Hold):
        shared_io.Transport(store, clock, inputs()).send(SOL, {})
    data = p.collect_only(run, inputs(), retrieved_at=run.clock.now())
    assert data["papers"] and not list(store.query("NIGHT", ""))
    with pytest.raises(Hold):
        p.collect_only(run, inputs(), retrieved_at=run.clock.now())
    with pytest.raises(Hold):
        start(run)
    approve(run, data)
    start(run)
    with pytest.raises(Hold):
        start(run)
    assert not list(store.query("NIGHT", ""))
    assert "period" in run.marker and "period" not in old.marker


def test_changed_step_cannot_be_sealed_during_start(old, monkeypatch):
    run = prepare(old)
    approve(run, p.collect_only(run, inputs(), retrieved_at=run.clock.now()))
    save = p._save

    def change(store, state, *rows):
        step = Store.get(store, p.PK, f"STEP#{state['revision']}")
        put(store, step, extra=1)
        save(store, state, *rows)

    monkeypatch.setattr(p, "_save", change)
    with pytest.raises(Hold):
        start(run)
    store, _, _ = shared_run.session(run)
    assert not Store.get(store, p.PK, "START")


def test_period_records_reject_direct_writes_and_aliases(live):
    store, _, _ = shared_run.session(live)
    previous = p.state_for(store)
    for target, pk, sk in (
        (live.base, store.partition(p.PK), "STATE"),
        (live.base, *p._LOCK),
        (store, p.PK, "STATE"),
        (store, p.INBOX, "RUN#" + str(manual.START)),
        (store, "OWNER_CONTROL", "PERIOD_LOCK"),
        (store, "OWNER_SETUP", "OWNER_RUN"),
    ):
        with pytest.raises(Hold, match="PERMISSION_DENIED"):
            target.commit(dict(pk=pk, sk=sk))
    assert p.state_for(store) == previous


def test_prior_issue_attempt_prevents_approval(old):
    run = prepare(old)
    data = p.collect_only(run, inputs(), retrieved_at=run.clock.now())
    store, _, _ = shared_run.session(run)
    store.commit(
        dict(
            pk="PROBE#" + str(manual.START),
            sk="TRY#old",
            event_id=next(iter(data["papers"])),
            status="SETTLED",
        )
    )
    with pytest.raises(Hold):
        approve(run, data)
    assert not list(Store.query(store, p.PK, "PAPERS#"))


def test_empty(old):
    run = prepare(old)
    data = p.collect_only(
        run, inputs(ir(at=minute(manual.START, 12))), retrieved_at=run.clock.now()
    )
    assert not data["papers"]
    with pytest.raises(Hold):
        approve(run, data)
    with pytest.raises(Hold):
        start(run)


def costs(run, **changes):
    from pjt03.operations.period_budget import confirm_costs, today

    store, _, _ = shared_run.session(run)
    confirm_costs(
        run,
        **(
            dict(
                cost_day=today(store),
                stops_clear=True,
                pending_clear=True,
                costs_verified=True,
                other_spent=0,
                other_pending=0,
                other_limit=0,
                other_routes="stopped",
            )
            | changes
        ),
    )


def ready(old):
    from test_paper_pilot import SAMPLE

    run = prepare(old)
    data = p.collect_only(
        run,
        inputs(
            ir(at=AT, title=SAMPLE["title"], abstract=" ".join(SAMPLE["facts"])),
            ir("2612.90002", at=AT),
        ),
        retrieved_at=run.clock.now(),
    )
    assert len(data["papers"]) == 2
    data["papers"].popitem()
    approve(run, data)
    start(run)
    return run


def test_send_period(old, monkeypatch):
    from test_operations import mock_services
    from test_six_articles import script

    from pjt03.adapters import models
    from pjt03.operations import runtime

    run = ready(old)
    costs(run, other_limit=1000, other_spent=300, other_pending=200, other_routes="enforced")
    store, sim, _ = shared_run.session(run)
    send, credential = models.send_once, runtime.credential
    calls = mock_services((store, sim), monkeypatch, legacy=False)
    script(monkeypatch, calls)
    fake = models.send_once
    monkeypatch.setattr(runtime, "credential", credential)
    wire, replies = [], []

    def callback(route, payload):
        wire.append(route)
        return replies.pop()

    def wrap(route, prompt, data, *args, **kwargs):
        replies.append(fake(route, prompt, data, *args, **dict(kwargs, api_key="fixture-openai")))
        return send(route, prompt, data, *args, **kwargs)

    monkeypatch.setattr(models, "send_once", wrap)
    res = shared_run.execute(run, inputs=replace(inputs(), feeds={}, send=callback))
    assert calls == ["select", "article", "check"], (
        res,
        store.get("NIGHT", str(FIRST)),
        list(store.query("PROBE#" + str(FIRST), "TRY#")),
    )
    assert len(wire) == 3
    assert len(list(store.query("NEWS", ""))) == 1
    total = store.get("PROBE_DAY#2027-01-01", "TOTAL")
    assert total["reserved_micro_usd"] == 0 and total["spent_micro_usd"] == sum(
        a["actual_micro_usd"] for a in store.query("PROBE#" + str(FIRST), "TRY#")
    )


PROBE = "PROBE#" + str(FIRST)
TOTAL = "PROBE_DAY#2027-01-01"
TEMP = WireReply(429, {}, "rate_limit_exceeded")


def drop(store, pk, sk):
    store.client.delete_item(TableName=store.table, Key=pack(dict(pk=store.partition(pk), sk=sk)))


def put(store, row, **changes):
    store.client.put_item(
        TableName=store.table, Item=pack(dict(row, pk=store.partition(row["pk"]), **changes))
    )


@pytest.fixture
def live(old):
    run = ready(old)
    costs(run)
    return run


def select(run, callback, **changes):
    store, sim, permit = shared_run.session(run)
    with shared_io.isolated(store, sim, replace(inputs(), send=callback, feeds={}, **changes)):
        (event,) = p.approved(store, sim, p.state_for(store))
        return Calls(Desk(store, sim, permit), FIRST, night_papers=True)(
            event, "select", lectures=LECTURES
        )


def no_send(*args):
    pytest.fail("Unexpected callback")


@pytest.mark.parametrize("field", ["send_until", "as_of"])
def test_execute_pins_collection_terms(old, field):
    run = prepare(old)
    batch = replace(inputs(), send_until=run.clock.now() + timedelta(hours=1))
    approve(run, p.collect_only(run, batch, retrieved_at=run.clock.now()))
    start(run)
    costs(run)
    # Both changes would fit the session's own deadlines and virtual date.
    changed = (
        batch.send_until + timedelta(seconds=1)
        if field == "send_until"
        else batch.as_of - timedelta(seconds=1)
    )
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        shared_run.execute(run, inputs=replace(batch, feeds={}, send=no_send, **{field: changed}))
    store, _, _ = shared_run.session(run)
    assert not store.get("NIGHT", str(FIRST))
    assert not list(store.query(PROBE, "TRY#"))


def test_only_temporary_can_retry(live):
    store, _, _ = shared_run.session(live)
    sent = []

    def temporary(*args):
        sent.append(1)
        return TEMP

    with pytest.raises(Pause):
        select(live, temporary)
    shared_run.move(live, AT + timedelta(minutes=30))
    run = current(live)
    with pytest.raises(Pause):
        select(run, temporary)
    assert len(sent) == 2
    assert store.get(TOTAL, "TOTAL")["spent_micro_usd"] == 0


@pytest.mark.parametrize(
    "what", ["before", "after", "unknown", "stop", "expiry", "cost", "rollover"]
)
def test_send_boundary(live, monkeypatch, what):
    store, _, _ = shared_run.session(live)
    original = Budget.reserve
    sent = []

    def change(self, *a, **kw):
        ticket = original(self, *a, **kw)
        if what == "before":
            drop(store, p.PK, "STATE")
        if what == "stop":
            put(store, Store.get(store, "PROBE_STOP", "openai"), stopped=True)
        if what == "rollover":
            live.clock.advance(86400)
        return ticket

    monkeypatch.setattr(Budget, "reserve", change)
    from pjt03.adapters import models

    real = models.send_once

    def wire(*a, **kw):
        if what == "expiry":
            live.clock.advance(10)
        if what == "cost":
            drop(store, p.PK, "COST#2027-01-01")
        return real(*a, **kw)

    monkeypatch.setattr(models, "send_once", wire)

    def callback(*a):
        sent.append(1)
        if what == "unknown":
            raise shared_io.SendRefused("PERMISSION_CHANGED")
        if what == "after":
            drop(store, p.PK, "STATE")
        return TEMP

    with pytest.raises((Hold, Pause)):
        select(
            live,
            callback,
            send_until=OWNER_STOP + timedelta(seconds=200)
            if what == "expiry"
            else OWNER_EXTENSION_STOP,
        )
    (attempt,) = store.query(PROBE, "TRY#")
    total = store.get(TOTAL, "TOTAL")
    assert len(sent) == int(what in ("after", "unknown"))
    if what == "unknown":
        assert attempt["status"] == "UNKNOWN" and total["reserved_micro_usd"] > 0
    else:
        assert total["reserved_micro_usd"] == 0
        assert attempt["outcome"] == ("TEMPORARY_FAILURE" if what == "after" else "CANCELLED")
    if what == "rollover":
        assert attempt.get("rollover_cancel_sk")
        with pytest.raises(Hold):
            select(live, no_send)
        costs(live)
        monkeypatch.setattr(Budget, "reserve", original)
        with pytest.raises(Pause):
            select(live, lambda *a: TEMP)
        assert len(list(store.query(PROBE, "TRY#"))) == 2
    else:
        with pytest.raises((Hold, Pause)):
            select(live, no_send)


@pytest.mark.parametrize(
    "key",
    [
        "run",
        "try",
        "pending",
        "stop",
        "total",
        "rollback",
        "state",
        "input",
        "papers",
        "cost",
        "start",
    ],
)
def test_loss_between_requests(live, key):
    store, _, _ = shared_run.session(live)
    state = Store.get(store, p.PK, "STATE")
    with pytest.raises(Pause):
        select(live, lambda *a: TEMP)
    pk, sk = {
        "run": (PROBE, "RUN#"),
        "try": (PROBE, "TRY#"),
        "pending": ("PROBE_PENDING", "PENDING#"),
        "stop": ("PROBE_STOP", "dev_openai"),
        "total": (TOTAL, "TOTAL"),
        "rollback": (TOTAL, "TOTAL"),
        "state": (p.PK, "STATE"),
        "input": (p.INBOX, "ITEM#"),
        "papers": (p.PK, "PAPERS#"),
        "cost": (p.PK, "COST#"),
        "start": (p.PK, "START"),
    }[key]
    (row,) = Store.query(store, pk, sk)
    if key == "rollback":
        put(store, row, revision=row["revision"] - 1)
    elif key == "state":
        put(store, state)
    else:
        drop(store, pk, row["sk"])
    shared_run.move(live, AT + timedelta(minutes=30))
    run = current(live)
    with pytest.raises(Hold):
        select(run, no_send)
    if key == "cost":
        with pytest.raises(Hold):
            costs(run)
    if key == "start":
        with pytest.raises(Hold):
            start(run)


def test_external_ceiling_and_attestations(old):
    run = ready(old)
    for changes in [
        dict(stops_clear=False),
        dict(costs_verified=1),
        dict(pending_clear=False),
        dict(other_limit=99, other_spent=50, other_pending=50),
        dict(other_routes="estimate"),
    ]:
        with pytest.raises(Hold):
            costs(run, **changes)
    with pytest.raises(Hold):
        select(run, no_send)
    costs(run, other_limit=700000, other_spent=650000, other_pending=50000)
    with pytest.raises(Pause, match="BUDGET_BLOCKED"):
        select(run, no_send)
    store, _, _ = shared_run.session(run)
    assert not store.get(TOTAL, "TOTAL") and not list(store.query(PROBE, "TRY#"))


@pytest.mark.parametrize("external", [0, 300000])
def test_existing_daily_spend_limits_development(old, external):
    run = ready(old)
    store, _, _ = shared_run.session(run)
    providers = dict(openai=dict(spent=3200000, reserved=0))
    store.commit(
        dict(
            pk=TOTAL,
            sk="TOTAL",
            limit_micro_usd=run.permit.limit,
            spent_micro_usd=3200000,
            reserved_micro_usd=0,
            providers=providers,
            allocation=dict(daily=providers),
        )
    )
    costs(run, other_limit=external, other_spent=external // 2, other_pending=external // 2)
    sent = []
    with pytest.raises(Pause) as error:
        select(run, lambda *a: sent.append(1) or TEMP)
    assert len(sent) == int(not external)
    if external:
        assert "BUDGET_BLOCKED" in str(error.value)
    total = store.get(TOTAL, "TOTAL")
    assert total["spent_micro_usd"] == 3200000 and not total["reserved_micro_usd"]


@pytest.mark.parametrize("winner", ["prepare", "reservation"])
def test_cutover_races_legacy_reservation(isolated, monkeypatch, winner):
    from test_owner_continuity import reserve, setup

    from pjt03.adapters.dynamo import Conflict

    run, store, clock, batch, _ = setup(isolated, monkeypatch)
    _confirm_continuity(run)
    original = run.base.commit
    old_commit = store.commit
    tickets = []

    def cutover():
        p.prepare(run, first_day=FIRST + timedelta(days=1), idle=True, settled=True)

    def reserve_first(*rows, **kw):
        tickets.append(reserve(store, clock))
        original(*rows, **kw)

    def switch_first(*rows, **kw):
        cutover()
        old_commit(*rows, **kw)

    with shared_io.isolated(store, clock, batch):
        if winner == "reservation":
            monkeypatch.setattr(run.base, "commit", reserve_first)
            with pytest.raises(Conflict):
                cutover()
            assert "period" not in current(run).marker
            Budget(store, run.permit.limit, 8192, 16384).settle(
                tickets[0], clock.now(), "CANCELLED"
            )
            assert store.get(TOTAL, "TOTAL")["reserved_micro_usd"] == 0
        else:
            monkeypatch.setattr(store, "commit", switch_first)
            with pytest.raises((Hold, ApiError)):
                reserve(store, clock)
            assert current(run).marker["period"]
            assert not list(Store.query(store, PROBE, "TRY#"))
        assert not any(r.get("active") for r in Store.query(store, "PROBE_PENDING", ""))


def next_slot(run, days):
    for _ in range(days):
        shared_run.advance(run, run.day + timedelta(days=1))
        run = current(run)
    shared_run.move(run, minute(run.day, 18, 3))
    return current(run)


def test_discovery_history_is_scoped_and_rechecks_stop(live, isolated, monkeypatch):
    from test_operations import call

    run = next_slot(live, 3)
    store, _, permit = shared_run.session(run)
    plan = store.get("SETUP", "READY")["discovery_plan"]
    night = dict(pk="NIGHT", grant=permit.grant, route_plan=p.fingerprint(plan))
    day = str(manual.START)
    store.commit(dict(night, sk=day, discovery_progress=dict(day=day)))
    newer = str(FIRST)
    shadow = dict(night, sk=newer, discovery_progress=dict(day=newer))
    isolated[0].commit(shadow)
    put(store, shadow, expires_at=int(OWNER_STOP.timestamp()))
    query = store.client.query
    requests = []

    def observe(**kw):
        result = query(**kw)
        if kw["ExpressionAttributeValues"][":pk"]["S"] == store.partition("NIGHT"):
            requests.append(kw)
            if len(requests) == 2:
                setup = run.base.get("SETUP", "READY")
                put(run.base, setup, paused=True, revision=setup["revision"] + 1)
        return result

    monkeypatch.setattr(store.client, "query", observe)
    assert call(isolated, "admin/discovery")["progress"]["day"] == day
    assert len(requests) == 1
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        call(isolated, "admin/discovery")
    assert len(requests) == 2


@pytest.mark.parametrize("evening", [False, True])
def test_first_day_is_a_floor(old, evening):
    if evening:
        shared_run.move(old, AT)
        old = current(old)
        p.prepare(old, first_day=FIRST + timedelta(days=1), idle=True, settled=True)
        run = current(old)
        with pytest.raises(Hold):
            p.collect_only(run, inputs(), retrieved_at=run.clock.now())
    else:
        run = prepare(old)
        data = p.collect_only(
            run, inputs(ir(at=minute(manual.START, 12))), retrieved_at=run.clock.now()
        )
        assert not data["papers"]
        with pytest.raises(Hold):
            start(run)
    run = next_slot(run, 3)
    at = AT + timedelta(days=3)
    data = p.collect_only(run, inputs(ir(at=at), at=at), retrieved_at=run.clock.now())
    assert data["day"] == "2026-12-22"
    with pytest.raises(Hold):
        start(run)
    approve(run, data)
    start(run)
    costs(run)


@pytest.mark.parametrize("started", [False, True])
def test_next_issue_needs_fresh_papers_but_keeps_real_ceiling(old, started):
    run = prepare(old)
    approve(run, p.collect_only(run, inputs(), retrieved_at=run.clock.now()))
    if started:
        start(run)
        costs(run, other_limit=700000)
    run = next_slot(run, 3)
    at = AT + timedelta(days=3)
    data = p.collect_only(run, inputs(ir("2612.90002", at=at), at=at), retrieved_at=run.clock.now())
    if not started:
        with pytest.raises(Hold):
            start(run)
        approve(run, data)
        start(run)
        return
    with pytest.raises(Hold):
        costs(run)
    approve(run, data)
    store, sim, permit = shared_run.session(run)
    with shared_io.isolated(store, sim, replace(inputs(at=at), feeds={}, send=no_send)):
        (event,) = p.approved(store, sim, p.state_for(store))
        sender = Calls(Desk(store, sim, permit), run.day + timedelta(days=1), night_papers=True)
        with pytest.raises(Pause, match="BUDGET_BLOCKED"):
            sender(event, "select", lectures=LECTURES)
    assert not store.get(TOTAL, "TOTAL")


def test_input_provenance_and_version_veto(old):
    from pjt03.common.clock import millis
    from pjt03.common.config import digest

    run = prepare(old)
    now = run.clock.now()
    for retrieved in (now - timedelta(milliseconds=1), now + timedelta(milliseconds=1)):
        with pytest.raises(Hold):
            p.collect_only(run, inputs(), retrieved_at=retrieved)
    with pytest.raises(Hold):
        p.collect_only(run, inputs(at=AT + timedelta(minutes=1)), retrieved_at=now)
    batch = inputs(
        ir(at=AT),
        ir(at=AT, version=2, announce_type="replace"),
        ir("2612.90002", at=AT),
        ir("2612.90003", at=AT, categories=("cs.CL",)),
        ir("2612.90004", at=AT - timedelta(hours=8)),
    )
    data = p.collect_only(run, batch, retrieved_at=now)
    assert data["retrieved_at"] == millis(now) and data["as_of"] == millis(AT)
    assert data["response_hash"] == digest(batch.feeds[early.URL].payload)
    store, _, _ = shared_run.session(run)
    (page,) = store.query(p.INBOX, "ITEM#")
    (item,) = page["items"]
    assert item["version"] == "2612.90002v1" and item["fetched_at"] == millis(now)
    with pytest.raises(Hold):
        p.approve_papers(run, approval=data, unique_across_ledgers=False)
    for key in data:
        with pytest.raises(Hold):
            approve(run, dict(data, **{key: {} if key == "papers" else "incorrect"}))
    approve(run, data)
    (row,) = store.query(p.PK, "PAPERS#")
    assert item["title"] not in str(row) and item["facts"][0] not in str(row)
    item["title"] += "!"
    put(store, Store.get(store, page["pk"], page["sk"]), items=[item])
    with pytest.raises(Hold):
        start(run)


@pytest.mark.parametrize(
    "target",
    [
        "preexisting",
        "unregistered",
        "search",
        "direct",
        "repair",
        "rights",
        "recheck",
        "rewrite",
        "correction",
        "old_cache",
        "old_attempt",
        "send_until",
    ],
)
def test_forbidden_routes(old, monkeypatch, target):
    from pjt03.discovery.search import QUERIES, Search

    if target == "preexisting":
        store, _, _ = shared_run.session(old)
        put(
            store,
            dict(
                pk=p.INBOX,
                sk="RUN#" + str(manual.START),
                revision=1,
                expires_at=int(OWNER_STOP.timestamp()),
                status="DONE",
            ),
        )
        run = prepare(old)
        with pytest.raises(Hold):
            p.collect_only(run, inputs(), retrieved_at=run.clock.now())
        return
    run = ready(old)
    costs(run)
    store, sim, permit = shared_run.session(run)
    with shared_io.isolated(store, sim, replace(inputs(), feeds={}, send=no_send)):
        events = p._read(store, sim, p.state_for(store))[2]
        sender = Calls(Desk(store, sim, permit), FIRST, night_papers=True)
        if target == "search":
            search = Search(store, sim, FIRST, permit.grant, permit.limit, no_send, send=no_send)
            with pytest.raises(Hold, match="PERMISSION_DENIED"):
                search(next(iter(QUERIES)))
        elif target == "direct":
            with pytest.raises(Hold):
                Budget(store, permit.limit, 1000, 1000).reserve(
                    FIRST,
                    sim.now(),
                    events[0].event_id,
                    "article",
                    "f" * 64,
                    route=SOL,
                    simulated=False,
                )
            with pytest.raises(shared_io.SendRefused):
                shared_io.rehearsal.get().send(SOL, {})
        else:
            kwargs = {
                "repair": dict(repair_phase="repair"),
                "recheck": dict(review_version=1),
                "rewrite": dict(rewrite_version=1),
                "correction": dict(correction_version=1),
            }.get(target, {})
            if target == "rights":
                sender.rights = {"until": 1}
            if target == "old_cache":
                monkeypatch.setattr(sender, "fingerprint", lambda *a, **kw: "f" * 64)
                store.commit(dict(pk="CACHE", sk="f" * 64, text="old"))
            if target == "old_attempt":
                store.commit(dict(pk=PROBE, sk="TRY#old", status="SETTLED"))
            if target == "send_until":
                run.clock.at = OWNER_EXTENSION_STOP - timedelta(seconds=190)
                costs(run)
            event = events[int(target == "unregistered")]
            with pytest.raises(Hold):
                sender(event, "select", lectures=LECTURES, **kwargs)
    assert not list(store.query(PROBE, "RUN#"))
    assert not store.get(TOTAL, "TOTAL")


@pytest.mark.parametrize(
    "pk,sk", [("PROBE_PENDING", "PENDING#old"), ("PROBE_STOP", "openai"), (TOTAL, "TOTAL")]
)
def test_expired_physical_controls_cannot_be_forgotten(old, pk, sk):
    run = ready(old)
    store, _, _ = shared_run.session(run)
    put(store, dict(pk=pk, sk=sk, revision=1, expires_at=int(OWNER_STOP.timestamp())))
    assert not store.get(pk, sk)
    with pytest.raises(Hold):
        costs(run)


@pytest.mark.parametrize("key", ["PAPERS#", "COST#", "START", "STATE", "STEP#1"])
def test_management_ttl_and_shape(live, key):
    store, _, _ = shared_run.session(live)
    rows = list(Store.query(store, p.PK, key))
    for row in rows:
        for changes in [dict(extra=1), dict(expires_at=store.expires - 1), dict(revision=True)]:
            put(store, row, **changes)
            with pytest.raises(Hold):
                select(live, no_send)
            put(store, row)
    assert not list(store.query(PROBE, "TRY#"))
