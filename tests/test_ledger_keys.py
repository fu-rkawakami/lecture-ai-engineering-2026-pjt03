"""The names, conditions and refusals that keep the manual run's ledger and the daily one apart."""

from datetime import datetime, timedelta

import pytest
from manual_case import RUN, begin, current
from test_early_operations import isolated as isolated
from test_manual_job import TOKEN, _setup_env
from test_operations import dispatch, start
from test_operations import env as env

from pjt03.adapters.dynamo import Conflict, Store, pack, unpack
from pjt03.common.clock import JST, millis
from pjt03.common.config import ConfigError, Hold, OperationsLedger
from pjt03.operations import manual, manual_job, runtime, shared_api, shared_run, worker
from pjt03.operations.owner_window import CURRENT, SEND_KEY, Window, same_revision
from pjt03.reader.contract import ApiError

NOW = datetime(2027, 1, 20, 12, tzinfo=JST)
SIM = "SIM#" + RUN + "#"


@pytest.fixture
def run(isolated, monkeypatch):
    isolated[1].at = NOW
    return begin(isolated, monkeypatch)


def writes(client, act):
    """The items of the one transaction that act() sends."""
    seen = []
    client.meta.events.register_first(
        "provide-client-params.dynamodb.TransactWriteItems",
        lambda params, **_: seen.append(params),
        unique_id="writes",
    )
    act()
    client.meta.events.unregister(
        "provide-client-params.dynamodb.TransactWriteItems", unique_id="writes"
    )
    (sent,) = seen
    out = []
    for item in sent["TransactItems"]:
        ((kind, part),) = item.items()
        assert part["TableName"] == OperationsLedger.table
        row = unpack(part.get("Key") or part["Item"])
        values = unpack(part.get("ExpressionAttributeValues", {}))
        out.append((kind, row, part["ConditionExpression"], values))
    return out


def test_every_ledger_has_its_own_keys(run):
    base = run.base
    plain = manual.plain(base)
    daily = Store(base.client, OperationsLedger())
    store = shared_run.session(run)[0]
    assert daily.key("NEWS", "a") == pack(dict(pk="DAILY#NEWS", sk="a"))
    assert plain.key("NEWS", "a") == pack(dict(pk="NEWS", sk="a"))
    assert store.key("NEWS", "a") == pack(dict(pk=SIM + "NEWS", sk="a"))
    # The permissions and the marker stand apart, and the day's spending is shared by every run.
    assert base.partition("SETUP") == SIM + "OWNER_SETUP" != store.partition("SETUP")
    assert base.partition(CURRENT[0]) == CURRENT[0] == "MANUAL#SETUP"
    assert store.partition("PROBE_DAY#2027-01-20") == "PROBE_DAY#2027-01-20"
    assert manual_job.SEND_KEY is SEND_KEY and SEND_KEY == ("MANUAL#SETUP", "SEND")
    for ledger, pk in ((base, "NEWS"), (store, "DAILY#NEWS"), (plain, "DAILY#NEWS")):
        with pytest.raises((Hold, ConfigError), match="PURPOSE_DENIED"):
            ledger.key(pk, "a")
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        Window(plain, RUN + "#")


@pytest.mark.parametrize("kind", ["manual", "scheduled"])
def test_a_write_names_every_condition(env, monkeypatch, request, kind):
    if kind == "manual":
        run = request.getfixturevalue("run")
        store, clock, permit = shared_run.session(run)
        grant, prefix = permit.grant, SIM
    else:
        store, clock = env
        start(env)
        grant, prefix = store.get("SETUP", "READY")["grant"], "DAILY#"
    now = millis(clock.now())
    end = now // 1000 + 86_400
    store.commit(lease := dict(pk="STATS", sk="RUN#1", owner="w", lease_until=now + 1))
    store.commit(dict(pk="STATS", sk="total", count=1))
    setup = store.get("SETUP", "READY")["revision"]
    sent = writes(
        store.client,
        lambda: store.commit(
            lease,
            dict(pk="NEWS", sk="a", grant=grant, expires_at=end),
            guard=("w", now),
            active_grant=grant,
            setup_revision=setup,
            unchanged=(("STATS", "total", 1), ("STATS", "other", None)),
        ),
    )
    news = dict(pk=prefix + "NEWS", sk="a", grant=grant, revision=1, expires_at=end)
    if kind == "manual":
        # AWS reads the real clock. The run's own end follows the simulated one.
        real = int((NOW + timedelta(days=30)).timestamp())
        news.update(expires_at=real, retention_until=real, sim_expires=end)
    revision = "#rev = :rev"
    expected = [
        (
            "ConditionCheck",
            dict(pk=prefix + "SETUP", sk="READY"),
            "#g = :g AND #p = :p AND attribute_not_exists(#r) AND attribute_not_exists(paused)"
            " AND #setup_rev = :setup_rev",
            {":g": grant, ":p": store.settings.purpose, ":setup_rev": setup},
        ),
        ("ConditionCheck", dict(pk=prefix + "STATS", sk="total"), revision, {":rev": 1}),
        ("ConditionCheck", dict(pk=prefix + "STATS", sk="other"), "attribute_not_exists(pk)", {}),
        (
            "Put",
            dict(pk=prefix + "STATS", sk="RUN#1", owner="w", lease_until=now + 1, revision=2),
            revision + " AND #who = :who AND lease_until > :now",
            {":rev": 1, ":who": "w", ":now": now},
        ),
        ("Put", news, "attribute_not_exists(pk)", {}),
    ]
    if kind == "manual":
        marker = {":rev": run.marker["revision"]}
        owner = {":rev": run.check()["revision"]}
        expected += [
            ("ConditionCheck", dict(pk=CURRENT[0], sk=CURRENT[1]), revision, marker),
            ("ConditionCheck", dict(pk=SIM + "OWNER_SETUP", sk="READY"), revision, owner),
        ]
    assert sent == expected


def test_a_lost_revision_is_not_a_missing_row(isolated, run, monkeypatch):
    """Only absent(), or None in unchanged, may say that there is no row."""
    base, clock = isolated
    for revision in (None, "1", True):
        with pytest.raises(Hold, match="STORE_CONFLICT"):
            same_revision(run.base, CURRENT, revision)
    base.commit(dict(pk="STATS", sk="total", count=1))
    for conditions in (
        dict(unchanged=(("STATS", "total", None),)),
        dict(unchanged=(("STATS", "total", 2),)),
    ):
        with pytest.raises(Conflict):
            base.commit(dict(pk="STATS", sk="x"), **conditions)

    manual.switch(base, clock, "owner", RUN, enabled=False)
    marker = base.get(*CURRENT)
    stop = dict(pk=SIM + "PROBE_STOP", sk="openai", stopped=False)
    base.client.put_item(TableName=base.table, Item=pack(stop))
    with pytest.raises(Hold, match="STORE_CONFLICT"):  # Refused before anything is written.
        begin(isolated, monkeypatch, run_id="c" * 32, replace=marker["revision"])
    assert base.get(*CURRENT) == marker


@pytest.mark.parametrize("wrong", ["table", "settings"])
def test_only_the_deployed_ledger_is_served(isolated, run, monkeypatch, wrong):
    base, clock = isolated
    _setup_env(monkeypatch)
    permission = base.get("CONTROL", "PERMISSION")["data"]
    store = Store(base.client, base.settings)
    if wrong == "table":
        store.table += "-copy"
    else:
        store.settings = OperationsLedger("daily")
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        manual_job.execute(store, clock, dict(token=TOKEN))
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        runtime.permit_for(store, permission)
    monkeypatch.setattr(worker, "ends_at", lambda store: None)
    with pytest.raises(ValueError, match="^$"):
        worker.execute(store, clock, dict(scheduled_at=clock.now().isoformat()))
    monkeypatch.setattr(shared_api, "route", lambda *a: pytest.fail("another ledger answered"))
    with pytest.raises(ApiError, match="FORBIDDEN"):
        dispatch((store, clock), "v1/session", run=RUN)


@pytest.mark.parametrize("event", [{}, dict(headers=None), dict(headers={})])
@pytest.mark.parametrize("started", [False, True])
def test_a_request_without_a_run_id_is_refused(isolated, monkeypatch, event, started):
    monkeypatch.setenv("MANUAL_ENABLED", "true")
    if started:
        isolated[1].at = NOW
        begin(isolated, monkeypatch)
    assert bool(current(isolated)) is started
    with pytest.raises(ApiError) as exc:
        shared_api.route(*isolated, "owner", True, "GET", "/api/admin/desk", {}, event)
    assert (exc.value.status, exc.value.code) == (409, "RUN_CHANGED")
