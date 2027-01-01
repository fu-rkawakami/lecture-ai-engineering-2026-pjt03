"""Owner cutover using only a synthetic local ledger, feed and transport."""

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

from pjt03.adapters.dynamo import pack
from pjt03.common.config import Hold
from pjt03.daily import early
from pjt03.daily.desk import minute
from pjt03.daily.policy import OWNER_EXTENSION_STOP, OWNER_STOP
from pjt03.operations import manual, owner_window, shared_io, shared_run
from pjt03.operations import owner_period as p
from pjt03.reader.contract import ApiError
from pjt03.run_control.costs import SOL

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
    for field in ("idle", "settled"):
        with pytest.raises(Hold):
            p.prepare(old, **(dict(first_day=FIRST, idle=True, settled=True) | {field: False}))
    with pytest.raises(Hold):
        p.prepare(old, first_day=manual.START, idle=True, settled=True)
    run = prepare(old)
    with pytest.raises(ApiError):
        shared_run.session(old)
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
