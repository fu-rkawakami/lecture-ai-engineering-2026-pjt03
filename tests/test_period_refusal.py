"""The verification period is withdrawn. A run that still carries its mark never spends.

Every run here is otherwise fully cleared to send, so only the mark can stop it.
"""

from dataclasses import replace
from datetime import date, timedelta

import pytest
from test_early_operations import isolated as isolated
from test_operations import env as env
from test_owner_continuity import reserve, setup
from test_owner_window_extension import _confirm_continuity
from test_window_shared_supply import VIRTUAL_DUE, _n_papers, _setup_window_shared

from pjt03.adapters.dynamo import pack
from pjt03.common.config import Hold
from pjt03.daily.calls import Calls
from pjt03.daily.desk import Desk
from pjt03.daily.policy import OWNER_STOP
from pjt03.discovery.search import Search, SearchPolicy
from pjt03.operations import manual, owner_window, shared_io, shared_run
from pjt03.run_control.costs import SOL, owner_window_supply

PERIOD = dict(id="d" * 32, floor="2026-12-18T12:00:00+09:00", first="2026-12-19", prepared=1)
SPENDING = ("PROBE#" + VIRTUAL_DUE, "PROBE_PENDING", "NEWS", "NIGHT")


@pytest.fixture(params=["before_stop", "extended"])
def ready(request, isolated, monkeypatch):
    if request.param == "extended":
        run, store, sim, inputs, calls = setup(isolated, monkeypatch)
        _confirm_continuity(run)
    else:
        _, clock, _, run = _setup_window_shared(
            isolated, monkeypatch, real_at=OWNER_STOP - timedelta(days=2)
        )
        store, sim, _ = shared_run.session(run)
        inputs = shared_io.Inputs(
            as_of=sim.now(), until=OWNER_STOP, send=lambda *a: pytest.fail("unexpected transport")
        )
        calls = _n_papers((store, sim), monkeypatch, 2)
    return run, inputs, calls


def marked(run):
    item = run.base.client.get_item(
        TableName=run.base.table,
        Key=pack(dict(pk=run.base.partition(manual.KEY[0]), sk=manual.KEY[1])),
    )["Item"]
    item["period"] = pack(dict(period=PERIOD))["period"]
    run.base.client.put_item(TableName=run.base.table, Item=item)
    run = manual.current(run.base, run.clock, "owner")
    assert run.marker["period"] == PERIOD
    return run


def unspent(store):
    assert not any(list(store.query(pk, "")) for pk in SPENDING)
    for day in ("2026-12-30", "2026-12-31", "2027-01-01"):
        assert not store.get("PROBE_DAY#" + day, "TOTAL")


def test_execute_refuses_before_any_reservation(ready):
    run, inputs, calls = ready
    run = marked(run)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        shared_run.execute(run, inputs=inputs)
    assert not calls
    unspent(shared_run.session(run)[0])


def test_the_same_run_spends_without_the_mark(ready):
    run, inputs, calls = ready
    assert shared_run.execute(run, inputs=inputs)["state"] in ("DONE", "PARTIAL")
    assert "article" in calls
    assert list(shared_run.session(run)[0].query("PROBE#" + VIRTUAL_DUE, "TRY#"))


def use(gate, io, permit, policy, event):
    store, sim = io.store, io.clock
    day = date.fromisoformat(VIRTUAL_DUE)
    with owner_window_supply(store, day, phase="initial"):
        if gate == "transport":
            io.check_send()
        elif gate == "reserve":
            reserve(store, sim, event=event)
        elif gate == "calls":
            # Refused before the event is looked at.
            Calls(Desk(store, sim, permit), day)(None, "select")
        else:
            Search(
                store,
                sim,
                day,
                permit.grant,
                permit.limit,
                lambda: pytest.fail("no credentials"),
                policy=policy,
            )._check()


@pytest.mark.parametrize(
    "gate, reason",
    [
        ("transport", "PERMISSION_CHANGED"),
        ("reserve", "PERMISSION_CHANGED"),
        ("calls", "PERMISSION_DENIED"),
        ("search", "PERMISSION_DENIED"),
    ],
)
def test_each_sender_refuses_on_its_own(ready, gate, reason):
    """Reaching a sender without execute must not open a way around the mark."""
    run, inputs, calls = ready
    inputs = replace(inputs, send=lambda *a: pytest.fail("sent"))
    store, sim, permit = shared_run.session(run)
    policy = None
    if gate == "search":
        binding = store.get("SETUP", "READY")
        plan = binding["discovery_plan"]
        policy = SearchPolicy(131072, plan["until"], True)
        plan.update(routes=["web_search"], search_bounds_verified=True)
        binding["web_search"] = policy.fingerprint
        store.commit(binding)
    with shared_io.isolated(store, sim, inputs):
        io = shared_io.rehearsal.get()
        # Web search is closed in the extension for its own, separate reason.
        if gate in ("transport", "reserve") or (gate == "search" and not io.extended_owner()):
            use(gate, io, permit, policy, "0" * 64)

    store, sim, permit = shared_run.session(marked(run))
    before = [list(store.query(pk, "")) for pk in SPENDING]
    with shared_io.isolated(store, sim, inputs):
        io = shared_io.rehearsal.get()
        with pytest.raises(Hold, match=reason):
            use(gate, io, permit, policy, "1" * 64)
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            io.send(SOL, {})
    assert before == [list(store.query(pk, "")) for pk in SPENDING]
    assert not calls


@pytest.mark.parametrize("trace", ["lock", "mark"])
def test_mark_or_lock_alone_blocks_continuity(isolated, monkeypatch, trace):
    run, store, _, _, _ = setup(isolated, monkeypatch)
    _confirm_continuity(run)
    owner_window.check_owner_continuity(store, run.clock.now())
    if trace == "lock":
        # Past cutovers wrote this row through a path that no longer exists.
        pk, sk = owner_window.PERIOD_LOCK
        row = dict(pk=run.base.partition(pk), sk=sk, revision=1)
        run.base.client.put_item(
            TableName=run.base.table, Item=pack(dict(row, expires_at=run.extension.expires_at))
        )
    else:
        run = marked(run)
        store, _, _ = shared_run.session(run)
    # Today's valid attestation no longer counts, and tomorrow's cannot be made.
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        owner_window.check_owner_continuity(store, run.clock.now())
    run.clock.advance(86400)
    with pytest.raises(Hold, match="PERMISSION_DENIED"):
        _confirm_continuity(run)


def test_mark_cannot_be_added_removed_or_aliased(ready):
    run, _, _ = ready
    store, _, _ = shared_run.session(run)
    with pytest.raises(Hold, match="PERMISSION_DENIED"):
        run.base.commit(dict(run.marker, period=PERIOD))
    for target, pk, sk in (
        (run.base, store.partition("PERIOD"), "STATE"),
        (run.base, *owner_window.PERIOD_LOCK),
        (store, "PERIOD", "STATE"),
    ):
        with pytest.raises(Hold, match="PERMISSION_DENIED"):
            target.commit(dict(pk=pk, sk=sk))
    run = marked(run)
    store, _, _ = shared_run.session(run)
    for change in (None, dict(PERIOD, id="other")):
        row = dict(run.marker, period=change)
        if change is None:
            del row["period"]
        with pytest.raises(Hold, match="PERMISSION_DENIED"):
            run.base.commit(row)
    for pk, sk in (
        ("OWNER_SETUP", "OWNER_RUN"),
        ("OWNER_CONTROL", "PERIOD_LOCK"),
        ("INBOX#cs.IR", "RUN#" + str(manual.START)),
    ):
        with pytest.raises(Hold, match="PERMISSION_DENIED"):
            store.commit(dict(pk=pk, sk=sk))
    assert manual.current(run.base, run.clock, "owner").marker == run.marker
