"""Keep the owner's ledger for good, and refuse every half-made or mistaken move. Synthetic only."""

from datetime import datetime, timedelta

import pytest
from manual_case import ROUTES, RUN, begin, current, permission, pin
from test_early_operations import isolated as isolated
from test_ledger_keys import writes
from test_manual_job import TOKEN, FakeContext, _seed_send_row, _setup_env
from test_manual_send import reserve
from test_manual_send import setup as sending
from test_manual_visibility import _setup_published_window
from test_operations import dispatch
from test_operations import env as env

from pjt03.adapters.dynamo import Conflict, Store, pack, unpack
from pjt03.common.clock import JST, millis
from pjt03.common.config import Hold, OperationsLedger
from pjt03.daily import retention
from pjt03.daily.desk import minute
from pjt03.operations import manual, manual_job, shared_run
from pjt03.operations.owner_window import CURRENT, Window, prepare
from pjt03.operations.shared_io import isolated as transport
from pjt03.reader.contract import ApiError

NOW = datetime(2027, 1, 20, 12, tzinfo=JST)
NEXT = "c" * 32
SIM = "SIM#" + RUN + "#"
REFUSALS = (Hold, ApiError, Conflict)


@pytest.fixture
def run(isolated, monkeypatch):
    isolated[1].at = NOW
    return begin(isolated, monkeypatch)


@pytest.fixture
def stopped(isolated, run, monkeypatch):
    """Stopped, with the server already naming the ledger. Only the pin itself is missing."""
    manual.switch(*isolated, "owner", RUN, enabled=False)
    monkeypatch.setenv("EDITORIAL_LEDGER_ID", RUN)
    return run


@pytest.fixture
def daily(isolated):
    """The ledger of the scheduled delivery, which shares the table."""
    store = Store(isolated[0].client, OperationsLedger())
    yield store
    store.client.delete_item(TableName=store.table, Key=store.key("SETUP", "READY"))


def table(base):
    rows = [unpack(r) for r in base.client.scan(TableName=base.table)["Items"]]
    return {(r["pk"], r["sk"]): r for r in rows}


def change(store, pk, sk, **values):
    """Write a row as another process would, always with a new revision."""
    row = store.get(pk, sk) or dict(pk=pk, sk=sk)
    row.update(values)
    Store.commit(store, {k: v for k, v in row.items() if v is not None})


def requests(client):
    """Every partition that is read or written from now on."""
    seen = set()

    def record(params, **_):
        for item in params.get("TransactItems", [dict(only=params)]):
            ((_, part),) = item.items()
            row = part.get("Key") or part.get("Item") or {}
            values = part.get("ExpressionAttributeValues", {})
            if pk := row.get("pk") or values.get(":pk"):
                seen.add(pk["S"])

    client.meta.events.register("provide-client-params.dynamodb", record)
    return seen


def test_pinning_changes_only_the_current_row(isolated, stopped):
    base, clock = isolated
    before = table(base)
    marker = before[CURRENT]
    sent = writes(
        base.client, lambda: shared_run.pin(base, clock, "owner", RUN, marker["revision"])
    )
    after = table(base)
    assert after.pop(CURRENT) == dict(marker, ledger_id=RUN, revision=marker["revision"] + 1)
    assert after == {k: v for k, v in before.items() if k != CURRENT}
    # The stop and both ledgers that could compete are conditions of the same transaction.
    assert [(kind, row["pk"], condition) for kind, row, condition, _ in sent] == [
        ("Put", CURRENT[0], "#rev = :rev"),
        ("ConditionCheck", SIM + "OWNER_SETUP", "#rev = :rev"),
        ("ConditionCheck", SIM + "SETUP", "#rev = :rev"),
        ("ConditionCheck", "SETUP", "#rev = :rev"),
        ("ConditionCheck", "DAILY#SETUP", "attribute_not_exists(pk)"),
    ]
    assert dispatch(isolated, "v1/session")["paused"] is True
    with pytest.raises(ApiError, match="UNAVAILABLE"):  # Never twice.
        shared_run.pin(base, clock, "owner", RUN, marker["revision"] + 1)


@pytest.mark.parametrize(
    "case",
    "server other_server run owner no_owner revision running revoked copy copy_revision pending"
    " december daily daily_revision".split(),
)
def test_pinning_refuses_anything_unconfirmed(isolated, stopped, daily, monkeypatch, case):
    base, clock = isolated
    args = dict(owner="owner", run_id=RUN, revision=stopped.marker["revision"])
    later = millis(NOW + timedelta(days=30))
    if case == "server":
        monkeypatch.delenv("EDITORIAL_LEDGER_ID")
    elif case == "other_server":
        monkeypatch.setenv("EDITORIAL_LEDGER_ID", NEXT)
    elif case == "run":
        args["run_id"] = NEXT
    elif case == "owner":
        args["owner"] = "other"
    elif case == "no_owner":
        args["owner"] = ""
    elif case == "revision":
        args["revision"] += 1
    elif case == "running":
        change(base, SIM + "OWNER_SETUP", "READY", paused=None)
    elif case == "revoked":
        change(base, SIM + "OWNER_SETUP", "READY", revoked=True)
    elif case == "copy":
        change(base, SIM + "SETUP", "READY", revoked=True)
    elif case == "pending":
        change(base, SIM + "PROBE_PENDING", "PENDING#x", active="k")
    elif case == "december":
        change(base, "SETUP", "READY", until=later)
    elif case == "daily":
        change(daily, "SETUP", "READY", until=later)
    else:
        pk = SIM + "SETUP" if case == "copy_revision" else "DAILY#SETUP"
        row = table(base).get((pk, "READY")) or dict(pk=pk, sk="READY", paused=True)
        row.pop("revision", None)
        base.client.put_item(TableName=base.table, Item=pack(row))
    before = table(base)
    with pytest.raises(REFUSALS):
        shared_run.pin(base, clock, **args)
    assert table(base) == before


@pytest.mark.parametrize(
    "saved, revision",
    [(1, 1.0), (1, True), (1, "1"), (1, None), (True, 1), (None, 1), (None, None), (0, 0)],
)
def test_pinning_takes_only_a_whole_revision(isolated, stopped, saved, revision):
    """1.0 and True equal 1 in Python. Neither is the revision that an operator confirmed."""
    base, clock = isolated
    row = base.get(*CURRENT)
    assert row["revision"] == 1
    base.client.put_item(TableName=base.table, Item=pack(dict(row, revision=saved)))
    before = table(base)
    with pytest.raises(ApiError, match="UNAVAILABLE"):
        shared_run.pin(base, clock, "owner", RUN, revision)
    assert table(base) == before


def test_a_window_from_before_the_pin_is_refused(isolated, run, monkeypatch):
    """It has the same run ID, but would stop and delete without the pinned conditions."""
    base, clock = isolated
    old = run.base
    store = shared_run.session(run)[0]
    store.commit(dict(pk="CACHE", sk="a", expires_at=1))
    (row,) = store.query("CACHE", "")
    pin(isolated, monkeypatch, run)
    before = table(base)
    for act in (
        lambda: manual.current(old, clock, "owner"),
        lambda: manual.switch(old, clock, "owner", RUN, enabled=False),
        lambda: retention._purge(store, row, expiry=1),
        lambda: store.get("CACHE", "a"),
    ):
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            act()
    assert table(base) == before


@pytest.mark.parametrize("server", [NEXT, None, ""])
def test_an_open_run_follows_the_server_setting(isolated, run, monkeypatch, server):
    base, clock = isolated
    new = pin(isolated, monkeypatch, run)
    store = shared_run.session(new)[0]
    if server is None:
        monkeypatch.delenv("EDITORIAL_LEDGER_ID")
    else:
        monkeypatch.setenv("EDITORIAL_LEDGER_ID", server)
    before = table(base)
    for act in (
        new.check,
        lambda: shared_run.session(new),
        lambda: shared_run.move(new, minute(NOW.date(), 18)),
        lambda: store.commit(dict(pk="STATS", sk="x")),
        lambda: store.get("NEWS", "x"),
    ):
        with pytest.raises(Hold, match="CONFIG_INVALID" if server == "" else "PURPOSE_DENIED"):
            act()
    assert table(base) == before


def test_a_window_from_before_the_setting_never_starts_a_run(isolated, run, monkeypatch):
    base, clock = isolated
    manual.switch(base, clock, "owner", RUN, enabled=False)
    win = Window(base, NEXT)
    args = dict(permit_data=permission(base), routes=ROUTES, bulletins=[])
    prepare(win, clock, "owner", **args)
    monkeypatch.setenv("EDITORIAL_LEDGER_ID", RUN)
    before = table(base)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        shared_run.start(win, clock, "owner", replace=run.marker["revision"])
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        prepare(win, clock, "owner", **args)
    assert table(base) == before


def test_an_earlier_run_is_never_pinned(isolated, run, monkeypatch):
    """Its stopped ledger is still whole, but the current row names a later run."""
    base, clock = isolated
    manual.switch(base, clock, "owner", RUN, enabled=False)
    begin(isolated, monkeypatch, run_id=NEXT, replace=run.marker["revision"])
    monkeypatch.setenv("EDITORIAL_LEDGER_ID", RUN)
    before = table(base)
    with pytest.raises(ApiError, match="UNAVAILABLE"):
        shared_run.pin(base, clock, "owner", RUN, before[CURRENT]["revision"])
    assert table(base) == before


@pytest.mark.parametrize("case", ["resumed", "restarted", "daily"])
def test_a_change_during_the_pin_wins(isolated, stopped, daily, monkeypatch, case):
    base, clock = isolated
    commit = Window.commit

    def change_first(self, *rows, **conditions):
        if case == "resumed":
            change(base, SIM + "OWNER_SETUP", "READY", paused=None)
        elif case == "restarted":
            change(base, *CURRENT, run_id=NEXT)
        else:
            change(daily, "SETUP", "READY", grant="g")
        commit(self, *rows, **conditions)

    monkeypatch.setattr(Window, "commit", change_first)
    with pytest.raises(Conflict):
        shared_run.pin(base, clock, "owner", RUN, stopped.marker["revision"])
    assert "ledger_id" not in base.get(*CURRENT)


def pin_elsewhere(env, monkeypatch, run):
    """Another terminal has the setting. This one still does not."""
    with monkeypatch.context() as other:
        other.setenv("EDITORIAL_LEDGER_ID", RUN)
        shared_run.pin(*env, "owner", RUN, run.marker["revision"])


def test_a_pin_during_an_earlier_resume_wins(isolated, run, monkeypatch):
    """A terminal without the setting has checked the stopped run, but not yet resumed it."""
    base, clock = isolated
    manual.switch(base, clock, "owner", RUN, enabled=False)
    transact, pinned = Store._transact, []

    def pin_first(self, actions):
        if not pinned:
            pinned.append(None)
            pin_elsewhere(isolated, monkeypatch, run)
            pinned[0] = table(base)
        transact(self, actions)

    monkeypatch.setattr(Store, "_transact", pin_first)
    with pytest.raises(REFUSALS) as refused:
        manual.switch(base, clock, "owner", RUN, enabled=True)
    assert table(base) == pinned[0]  # Still stopped, and pinned.
    assert pinned[0][SIM + "OWNER_SETUP", "READY"]["paused"] is True
    assert pinned[0][CURRENT]["ledger_id"] == RUN
    assert refused.type is Conflict


@pytest.mark.parametrize("during", [False, True])
def test_preparing_a_run_never_follows_a_pin(isolated, run, monkeypatch, during):
    """A terminal without the setting leaves no permission behind, whenever the pin came."""
    base, clock = isolated
    manual.switch(base, clock, "owner", RUN, enabled=False)
    args = dict(permit_data=permission(base), routes=ROUTES, bulletins=[])
    win = Window(base, NEXT)
    transact, pinned = Store._transact, []

    def pin_first(self, actions):
        if not pinned:
            pinned.append(None)
            pin_elsewhere(isolated, monkeypatch, run)
            pinned[0] = table(base)
        transact(self, actions)

    if during:
        monkeypatch.setattr(Store, "_transact", pin_first)
    else:
        pin_elsewhere(isolated, monkeypatch, run)
        pinned.append(table(base))
    try:
        prepare(win, clock, "owner", **args)
    except REFUSALS as exc:
        refused = type(exc)
    else:
        refused = None
    assert table(base) == pinned[0]  # No permission row, and the pin is whole.
    assert pinned[0][CURRENT]["ledger_id"] == RUN
    assert refused is Conflict


def test_a_deletion_from_before_the_pin_is_refused(isolated, run, monkeypatch):
    base, clock = isolated
    store = shared_run.session(run)[0]
    store.commit(dict(pk="CACHE", sk="a", expires_at=1))
    (row,) = store.query("CACHE", "")
    manual.switch(base, clock, "owner", RUN, enabled=False)
    pin_elsewhere(isolated, monkeypatch, run)
    before = table(base)
    with pytest.raises(ApiError, match="UNAVAILABLE"):
        retention._purge(store, row, expiry=1)
    assert table(base) == before


@pytest.mark.parametrize(
    "server, row",
    [
        (RUN, None),  # Deployed, but not pinned: nothing is pinned by itself.
        (None, RUN),
        (NEXT, RUN),
        (RUN, NEXT),
        (RUN, "missing"),
        *[(bad, row) for bad in ("", " ", "B" * 32, "b" * 31, RUN + "\n") for row in (None, RUN)],
    ],
)
def test_half_a_move_is_refused_everywhere(isolated, run, monkeypatch, server, row):
    base, clock = isolated
    _setup_env(monkeypatch)
    _seed_send_row(base, run)
    if row == "missing":
        base.client.delete_item(TableName=base.table, Key=base.key(*CURRENT))
    elif row:
        change(base, *CURRENT, ledger_id=row)
    if server is not None:
        monkeypatch.setenv("EDITORIAL_LEDGER_ID", server)
    before = table(base)
    revision = before.get(CURRENT, {}).get("revision")
    for act in (
        lambda: manual.current(base, clock, "owner", stopped=True),
        lambda: manual.switch(base, clock, "owner", RUN, enabled=False),
        lambda: manual_job.execute(base, clock, dict(token=TOKEN), FakeContext()),
        lambda: dispatch(isolated, "v1/session", run=RUN),
        lambda: dispatch(isolated, "v1/news", run=RUN),
        lambda: dispatch(isolated, "admin/desk", run=RUN),
        lambda: shared_run.start(Window(base, NEXT), clock, "owner", replace=revision),
    ):
        with pytest.raises((Hold, ApiError)):  # Before any write is tried.
            act()
    assert table(base) == before
    if server not in (None, RUN, NEXT):
        with pytest.raises(Hold, match="CONFIG_INVALID"):
            Window(base, RUN)


def test_the_ledger_and_the_run_are_never_mistaken(isolated, run, monkeypatch):
    """A later run on the same ledger reads and writes only the ledger, under its own run ID."""
    base, clock = isolated
    shared_run.session(run)[0].commit(dict(pk="NEWS", sk="old", grant=run.permit.grant))
    new = pin(isolated, monkeypatch, run, run_id=NEXT)
    seen = requests(base.client)
    store, sim, permit = shared_run.session(new)
    assert store.get("NEWS", "old")["grant"] == permit.grant
    store.commit(dict(pk="NEWS", sk="new", grant=permit.grant), active_grant=permit.grant)
    shared_run.move(new, minute(NOW.date(), 18, 3))
    manual.switch(base, clock, "owner", NEXT, enabled=False)
    manual.switch(base, clock, "owner", NEXT, enabled=True)
    assert dispatch(isolated, "v1/session")["run_id"] == NEXT
    assert dispatch(isolated, "admin/costs", run=NEXT)
    assert SIM + "NEWS" in seen and not [pk for pk in seen if NEXT in pk]
    # The current row and the real day's spending keep their own keys.
    assert {pk.split("#")[0] for pk in seen if not pk.startswith(SIM)} == {"MANUAL", "PROBE_DAY"}
    marker = base.get(*CURRENT)
    assert (marker["run_id"], marker["ledger_id"]) == (NEXT, RUN)

    before = table(base)
    # A process that opened the same ledger while it still named the earlier run.
    late = manual.Run(Window(base, RUN), clock, dict(marker, run_id=RUN))
    old = shared_run.Scoped(late)
    for act in (
        lambda: old.commit(dict(pk="NEWS", sk="late", grant=permit.grant)),
        lambda: shared_run.execute(late),
        lambda: shared_run.move(late, minute(NOW.date(), 19)),
        lambda: manual.switch(base, clock, "owner", RUN, enabled=False),
        lambda: manual.current(Window(base, RUN), clock, "owner"),
        lambda: dispatch(isolated, "admin/desk", run=RUN),
    ):
        with pytest.raises(ApiError, match="RUN_CHANGED"):
            act()
    assert table(base) == before


def test_a_send_permission_from_before_the_pin_is_void(isolated, run, monkeypatch):
    base, clock = isolated
    _setup_env(monkeypatch)
    _seed_send_row(base, run)
    pin(isolated, monkeypatch, run)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        manual_job.execute(base, clock, dict(token=TOKEN), FakeContext())


def test_every_write_holds_the_run_the_ledger_and_the_stop(isolated, run, monkeypatch):
    base, clock = isolated
    new = pin(isolated, monkeypatch, run)
    store, sim, permit = shared_run.session(new)
    end = int(sim.now().timestamp())
    for sk in ("a", "b"):
        store.commit(dict(pk="CACHE", sk=sk, expires_at=end))
    guards = [CURRENT, (SIM + "OWNER_SETUP", "READY")]

    def guarded(act):
        sent = writes(base.client, act)
        rows = [(row["pk"], row["sk"]) for _, row, *_ in sent]
        assert len(set(rows)) == len(rows)  # A row that changes carries its own condition.
        assert all("#rev = :rev" in c or "attribute_not_exists" in c for *_, c, _ in sent)
        return set(rows) >= set(guards)

    assert guarded(lambda: store.commit(dict(pk="STATS", sk="x")))
    assert guarded(lambda: shared_run.move(new, minute(NOW.date(), 18)))
    new = current(isolated)
    assert guarded(lambda: manual.switch(base, clock, "owner", RUN, enabled=False))
    manual.switch(base, clock, "owner", RUN, enabled=True)
    store = shared_run.session(new)[0]
    row, other = store.query("CACHE", "")
    assert guarded(lambda: retention._purge(store, row, expiry=end))
    assert not store.get("CACHE", "a")

    # A switch or a deletion that began before the current row changed has no effect.
    check = manual.Run.check

    def change_after(self, **kwargs):
        setup = check(self, **kwargs)
        monkeypatch.setattr(manual.Run, "check", check)
        change(base, *CURRENT, run_id=NEXT)
        return setup

    monkeypatch.setattr(manual.Run, "check", change_after)
    with pytest.raises(Hold, match="STORE_CONFLICT"):
        retention._purge(store, other, expiry=end)
    assert (SIM + "CACHE", "b") in table(base)


def test_published_articles_stay_readable_after_a_stop(isolated, monkeypatch):
    """The pin moves no article. While stopped, only the session answers."""
    ctx = _setup_published_window(isolated, monkeypatch)
    base, clock = isolated
    (news,) = ctx["rows"]
    listed = dispatch(isolated, "v1/news")
    detail = dispatch(isolated, "v1/news/" + news["sk"])
    ledger = {k: v for k, v in table(base).items() if k[0].startswith(SIM + "NEWS")}
    pin(isolated, monkeypatch, current(isolated))
    assert [i["entry_id"] for i in listed["items"]] == [news["sk"]]
    for _ in range(2):
        manual.switch(base, clock, "owner", RUN, enabled=False)
        assert dispatch(isolated, "v1/session")["paused"] is True
        for path in ("v1/news", "v1/news/" + news["sk"], "admin/desk", "admin/costs"):
            with pytest.raises(Hold, match="PERMISSION_CHANGED"):
                dispatch(isolated, path)
        manual.switch(base, clock, "owner", RUN, enabled=True)
        assert dispatch(isolated, "v1/news") == listed
        again = dispatch(isolated, "v1/news/" + news["sk"])
        assert again["article"] == detail["article"]
    assert ledger == {k: v for k, v in table(base).items() if k in ledger}
    assert {base.get(*CURRENT)[k] for k in ("run_id", "ledger_id")} == {RUN}


def test_a_stop_while_sending_keeps_the_reservation(isolated, monkeypatch):
    base, clock = isolated
    run, *_, batch, _ = sending(isolated, monkeypatch)
    store, sim, _ = shared_run.session(pin(isolated, monkeypatch, run))
    with transport(store, sim, batch):
        reserve(store, sim)
        manual.switch(base, clock, "owner", RUN, enabled=False)
        before = table(base)
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            reserve(store, sim, "f" * 64)
        assert table(base) == before
        manual.switch(base, clock, "owner", RUN, enabled=True)
        with pytest.raises(Hold, match="OUTCOME_UNKNOWN"):
            reserve(store, sim)
    (row,) = base.query(SIM + "PROBE_PENDING", "")
    (day,) = [v for k, v in table(base).items() if k[0].startswith("PROBE_DAY#")]
    assert row["active"] and day["reserved_micro_usd"] > 0


def test_a_pinned_ledger_is_never_started_over(isolated, run, monkeypatch):
    base, clock = isolated
    args = dict(permit_data=permission(base), routes=ROUTES, bulletins=[])
    prepare(Window(base, NEXT), clock, "owner", **args)  # Ready before the pin.
    pin(isolated, monkeypatch, run)
    manual.switch(base, clock, "owner", RUN, enabled=False)
    before = table(base)
    revision = base.get(*CURRENT)["revision"]
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        begin(isolated, monkeypatch, run_id=NEXT, replace=revision)
    monkeypatch.delenv("EDITORIAL_LEDGER_ID")
    with pytest.raises(ApiError, match="UNAVAILABLE"):
        shared_run.start(Window(base, NEXT), clock, "owner", replace=revision)
    assert table(base) == before
    monkeypatch.setenv("EDITORIAL_LEDGER_ID", RUN)
    for pk in ("OWNER_SETUP", "OWNER_CONTROL"):  # Not even when its permission is gone.
        for key in [k for k in before if k[0] == SIM + pk]:
            base.client.delete_item(TableName=base.table, Key=base.key(*key))
    lost = table(base)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        prepare(
            Window(base, NEXT),
            clock,
            "owner",
            permit_data=permission(base),
            routes=ROUTES,
            bulletins=[],
        )
    assert table(base) == lost
