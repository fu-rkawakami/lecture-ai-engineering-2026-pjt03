"""The run's own ledger and clock: what is kept, for how long, and what never opens a connection."""

from datetime import date, datetime, timedelta

import pytest
from manual_case import begin, current, inputs
from test_daily_harvest import issue
from test_early_harvest import ir
from test_early_operations import isolated as isolated
from test_operations import call, mock_services
from test_operations import env as env

from pjt03.adapters.dynamo import Conflict, pack
from pjt03.common.clock import JST, millis, slot_id
from pjt03.common.config import Hold
from pjt03.common.rehearsal import rehearsal
from pjt03.daily import early
from pjt03.daily.desk import minute
from pjt03.operations import shared_io, shared_run, worker
from pjt03.reader.contract import ApiError

START = datetime(2027, 1, 20, 12, tzinfo=JST)
RETENTION = timedelta(days=30)


@pytest.fixture
def run(isolated, monkeypatch):
    isolated[1].at = START
    run = begin(isolated, monkeypatch)
    shared_run.move(run, minute(run.day, 18, 3))
    return current(isolated)


def raw(store, pk, sk):
    return super(shared_run.Scoped, store).get(pk, sk)


def put(store, pk, sk, **row):
    item = pack(dict(row, pk=store.partition(pk), sk=sk))
    store.client.put_item(TableName=store.table, Item=item)


def test_the_simulated_clock_only_moves_forward(isolated, run, monkeypatch):
    store, sim, _ = shared_run.session(run)
    calls = mock_services((store, sim), monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert shared_run.execute(run, inputs=inputs(run))["state"] in ("DONE", "PARTIAL")
    assert shared_run.execute(run, inputs=inputs(run))["state"] == "DUPLICATE"
    assert [c for c in calls if c != "rss"] == ["select", "article", "check", "question"]
    for at in (
        minute(run.day, 18),
        minute(run.day, 19, 0).replace(second=1),
        minute(run.day + timedelta(days=1), 16),
    ):
        with pytest.raises(ApiError):
            shared_run.move(run, at)
    for target in (run.day, run.day - timedelta(days=1)):
        with pytest.raises(ApiError):
            shared_run.advance(run, target)
    shared_run.move(run, minute(run.day, 19))
    with pytest.raises(ApiError):  # A handle from before the move cannot write.
        store.commit(dict(pk="STATS", sk="late"))
    # Days without news are skipped. The marker keeps the day on which the run began.
    target = run.day + timedelta(days=5)
    assert shared_run.advance(current(isolated), target)["state"] == "NO_PUBLICATION"
    latest = current(isolated)
    assert (latest.day, latest.marker["first_day"]) == (target, str(run.day))
    assert rehearsal.get() is None


def test_start_day_is_between_the_first_edition_and_today(isolated, monkeypatch):
    isolated[1].at = START
    for letter, day in (
        ("1", early.FIRST_RUN.date() - timedelta(days=1)),
        ("2", date(2027, 1, 21)),
    ):
        with pytest.raises(ApiError):
            begin(isolated, monkeypatch, run_id=letter * 32, day=day)
    assert begin(isolated, monkeypatch, day=early.FIRST_RUN.date()).day == early.FIRST_RUN.date()


def test_text_lasts_thirty_days_and_saving_again_never_extends_it(isolated, run):
    store, _, permit = shared_run.session(run)
    clock = run.clock
    end = int((START + RETENTION).timestamp())
    rows = [dict(pk=pk, sk="text", grant=permit.grant) for pk in ("NEWS", "CACHE", "REVIEW")]
    rows.append(dict(pk="INBOX#cs.IR", sk="RUN#x"))
    store.commit(*rows)
    clock.at += timedelta(days=29)
    fresh, _, _ = shared_run.session(run)
    for row in rows:
        saved = fresh.get(row["pk"], row["sk"])
        assert saved["retention_until"] == end
        fresh.commit(dict(saved, retention_until=end + 999))
        assert raw(store, row["pk"], row["sk"])["expires_at"] == end
    clock.at = START + RETENTION - timedelta(milliseconds=1)
    assert fresh.get("NEWS", "text")
    clock.at = START + RETENTION
    for row in rows:
        held = dict(row, revision=2)
        assert not fresh.get(row["pk"], row["sk"]) and not list(fresh.query(row["pk"], ""))
        assert raw(store, row["pk"], row["sk"])  # Still stored: TTL deletes later.
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            fresh.commit(held)


@pytest.mark.parametrize("field", ["until", "material_until", "retention_until", "rights"])
def test_the_first_end_wins(isolated, run, field):
    store, sim, permit = shared_run.session(run)
    end = START + timedelta(hours=3)
    row = dict(pk="NEWS", sk="short", grant=permit.grant)
    if field == "rights":
        batch = inputs(run)
        row["release"] = dict(rights=dict(until=millis(end)))
    else:
        batch = inputs(run, **{field: end})
    with shared_io.isolated(store, sim, batch):
        store.commit(row)
        store.commit(dict(pk="NIGHT", sk="kept", state="DONE"))
    assert raw(store, "NEWS", "short")["expires_at"] == int(end.timestamp())
    run.clock.at = end
    assert not store.get("NEWS", "short") and call(isolated, "admin/desk")["articles"] == []
    assert store.get("NIGHT", "kept")["state"] == "DONE"


def test_text_without_an_end_is_unusable(isolated, run):
    store, _, permit = shared_run.session(run)
    put(store, "NEWS", "a" * 64, grant=permit.grant, state="READY", revision=1)
    assert not store.get("NEWS", "a" * 64) and not list(store.query("NEWS", ""))
    assert call(isolated, "admin/desk")["articles"] == []
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        store.commit(dict(pk="NEWS", sk="a" * 64, revision=1))
    with pytest.raises(Conflict):
        store.commit(dict(pk="NEWS", sk="a" * 64))


def test_costs_stops_and_settings_never_expire(run):
    store, sim, _ = shared_run.session(run)
    records = [
        ("PROBE_DAY#2027-01-20", "TOTAL"),
        ("PROBE#2027-01-21", "TRY#x#1"),
        ("PROBE_PENDING", "PENDING#x"),
        ("PROBE_STOP", "openai"),
        ("DISCOVERY_STOP", "official"),
        ("DISCOVERY_CURSOR", "official#slot"),
        ("PRIMARY_CURSOR", "d" * 64),
        ("STATS", "2027-01-20#LIST"),
        ("RESOLUTION", "r"),
        ("INBOX#cs.IR", "STATE"),
    ]
    with shared_io.isolated(store, sim, inputs(run, until=START + timedelta(hours=1))):
        store.commit(*(dict(pk=pk, sk=sk) for pk, sk in records))
    run.clock.advance(400 * 86400)
    later, _, _ = shared_run.session(run)
    for pk, sk in records:
        assert later.get(pk, sk) and "expires_at" not in raw(store, pk, sk)
    assert raw(store, *records[0])["pk"] == "PROBE_DAY#2027-01-20"  # Shared by every run.


def test_simulated_expiry_is_kept_apart_from_the_real_one(run):
    from pjt03.daily.retention import expire

    store, sim, _ = shared_run.session(run)
    expires = int(sim.now().timestamp()) + 1
    store.commit(dict(pk="CACHE", sk="sample", expires_at=expires))
    assert raw(store, "CACHE", "sample")["expires_at"] == int((START + RETENTION).timestamp())
    assert store.get("CACHE", "sample")["expires_at"] == expires
    expire(store, minute(run.day + timedelta(days=1), 1))
    assert not store.get("CACHE", "sample")


def test_an_expired_row_may_be_replaced_but_not_a_live_one(run, monkeypatch):
    store, sim, _ = shared_run.session(run)
    put(store, "OP", "old", expires_at=int(START.timestamp()), revision=3)
    fresh = dict(pk="OP", sk="old", expires_at=int((START + timedelta(hours=1)).timestamp()))
    assert not store.get("OP", "old")
    store.commit(fresh)
    assert fresh["revision"] == 4
    slot = dict(pk="SCHEDULED", sk=slot_id(sim.now()), started=millis(sim.now()), state="RUNNING")
    store.commit(dict(slot))
    with pytest.raises(Conflict):
        store.commit(dict(slot))
    at = dict(scheduled_at=sim.now().isoformat())
    assert worker.execute(store, sim, at, lane="job")["state"] == "DUPLICATE"


def test_missing_inputs_and_no_permission_to_send_never_open_connections(run, monkeypatch):
    from pjt03.adapters import models
    from pjt03.daily.harvest import HarvestError, fetch
    from pjt03.discovery.primary import Invalid, safe_get
    from pjt03.operations import runtime
    from pjt03.run_control.costs import SOL

    store, sim, _ = shared_run.session(run)
    at = sim.now()
    end = minute(run.day + timedelta(days=1), 0)
    window = dict(start=end - timedelta(days=2), end=end, purpose="early")
    url = "https://example.org/source"

    def fail(*args, **kwargs):
        pytest.fail("live access")

    monkeypatch.setattr(runtime, "client", fail)
    with shared_io.isolated(store, sim, None):
        with pytest.raises(Hold, match="PERMISSION_DENIED"):
            runtime.credential("openai")
        with pytest.raises(Invalid):
            safe_get(url, (url,))
        with pytest.raises(HarvestError):
            fetch(at, **window)
    with pytest.raises(Hold):
        shared_run.execute(run, inputs=inputs(run, as_of=at + timedelta(seconds=1)))
    assert not list(store.query("SCHEDULED", ""))
    sent = []
    batch = inputs(
        run,
        feeds={early.URL: issue(ir(at=at), at=at)},
        documents={url: b"fixture"},
        send=lambda route, body: sent.append(route) or models.WireReply(200, {}),
    )
    with shared_io.isolated(store, sim, batch):
        assert safe_get(url, (url,)) == b"fixture"
        assert len(fetch(at, **window)) == 1
        assert runtime.credential("openai") == "isolated-transport"
        assert models._send_http(SOL, {}, b"{}", fail).status == 200
        with pytest.raises(Hold, match="ROUTE_DENIED"):
            rehearsal.get().send("google", {})
    assert sent == [SOL]


def test_draft_and_derived_copies_keep_source_retention_deadline(isolated, monkeypatch):
    from pjt03.daily.desk import Desk
    from pjt03.daily.revision import FIELDS, edit

    real_start = datetime(2027, 1, 5, 12, tzinfo=JST)
    isolated[1].at = real_start
    run = begin(isolated, monkeypatch, day=date(2027, 1, 5))
    shared_run.move(run, minute(run.day, 16))
    run = current(isolated)
    store, sim, _ = shared_run.session(run)
    calls = mock_services((store, sim), monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert shared_run.execute(run, inputs=inputs(run, send=None, send_until=None))["state"] in (
        "WAITING",
        "PARTIAL",
    )
    assert not [c for c in calls if c != "rss"]
    end = int((real_start + RETENTION).timestamp())
    inbox_row = raw(store, "INBOX#cs.IR", f"ITEM#{run.day}#00000000")
    assert inbox_row["expires_at"] == end
    # Advance only real time by 25 days, then draft on the same simulated day.
    isolated[1].at = real_start + timedelta(days=25)
    shared_run.move(run, minute(run.day, 18, 3))
    run = current(isolated)
    store, sim, permit = shared_run.session(run)
    calls = mock_services((store, sim), monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert shared_run.execute(run, inputs=inputs(run))["state"] in ("DONE", "PARTIAL")
    (news,) = list(store.query("NEWS", ""))
    assert raw(store, "NEWS", news["sk"])["expires_at"] == end
    assert news["retention_until"] == end
    for cache_row in store.query("CACHE", ""):
        assert raw(store, "CACHE", cache_row["sk"])["expires_at"] == end
    # Edit must keep the original retention deadline, never extending it.
    desk = Desk(store, sim, permit)
    changes = {k: news["item"][k] for k in FIELDS}
    changes["title"] += "の検討"
    edit(desk, news["sk"], news["revision"], "article", changes, "事実確認")
    assert raw(store, "NEWS", news["sk"])["expires_at"] == end
    # Once the original 30-day deadline passes, both source and draft are unusable.
    isolated[1].at = real_start + RETENTION
    run = current(isolated)
    expired_store, expired_sim, expired_permit = shared_run.session(run)
    assert not expired_store.get("INBOX#cs.IR", f"ITEM#{run.day}#00000000")
    assert not expired_store.get("NEWS", news["sk"])
    assert not Desk(expired_store, expired_sim, expired_permit).admin()
