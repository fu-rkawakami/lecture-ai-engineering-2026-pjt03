"""Synthetic receipts only. No paid calls, owner records or publisher material."""

from datetime import timedelta

import pytest
from botocore.exceptions import ClientError
from test_early_operations import isolated as isolated
from test_fact_replay import invoke, setup
from test_operations import env as env
from test_operations import mock_services

from pjt03.adapters import models
from pjt03.adapters.dynamo import Conflict, pack
from pjt03.common.config import Hold, digest, encoded
from pjt03.daily import early
from pjt03.daily.desk import Desk, minute
from pjt03.daily.retention import expire
from pjt03.evaluation import replay_receipts as receipts
from pjt03.operations import fact_replay as replay


def _ready(isolated, monkeypatch, n=1):
    desk, board, sources = setup(isolated)
    ids = replay.install(desk, board, sources[:n], development=False)
    calls = mock_services(isolated, monkeypatch)
    for eid in ids:
        assert invoke(isolated, eid)["state"] == "SELECTED"
        assert invoke(isolated, eid, "replay_reviewed_facts")["state"] == "READY"
    calls.clear()
    return desk, board, ids, calls


def _receipts(store):
    return list(store.query("CACHE", receipts.PREFIX))


def test_arrival_survives_decision_and_evidence_expiry_only(isolated, monkeypatch):
    store, clock = isolated
    desk, board, (eid,), calls = _ready(isolated, monkeypatch)
    (original,) = _receipts(store)
    assert original.keys() == {
        "pk",
        "sk",
        "board",
        "anchor",
        "original_revision",
        "last_settled_at",
        "proof",
        "sha256",
        "revision",
        "expires_at",
    }
    assert original["expires_at"] == int(early.STOP.timestamp())
    assert eid.encode() not in encoded(original)
    assert original["revision"] == 1
    assert receipts.verified_funnel(desk, desk.admin())["ready"] == 1
    desk.decide(eid, 1, "reject", "確認済み", confirmed=True)
    assert receipts.verified_funnel(desk, desk.admin())["ready"] == 0
    clock.at = minute(replay.DAY, 7, 16)
    expire(store, clock.at)
    assert not store.get("CACHE", replay.PREFIX + eid)
    assert list(store.query("CACHE", "")) == [original]
    assert receipts.historical_funnel(desk, board) == dict(total=50, arrived=1, target_met=False)
    with pytest.raises(Hold):
        receipts.historical_funnel(desk, "0" * 64)
    with pytest.raises(Hold):
        receipts.backfill_arrivals(desk, [], board, apply=True)
    expire(store, early.STOP - timedelta(seconds=1))
    assert _receipts(store) == [original]
    clock.at = early.STOP
    with pytest.raises(Hold):
        receipts.historical_funnel(desk, board)
    expire(store, clock.at)
    assert not _receipts(store)
    assert not calls


def test_insert_conflict_cannot_create_news_or_replace_receipt(isolated, monkeypatch):
    desk, board, sources = setup(isolated)
    (eid,) = replay.install(desk, board, sources[:1])
    mock_services(isolated, monkeypatch)
    store = desk.store
    assert invoke(isolated, eid)["state"] == "SELECTED"
    job = store.get(replay.PK, replay.PREFIX + eid)
    key = receipts.PREFIX + digest(encoded([board, job["spec"]["rights"]["replay_id"]]))
    sentinel = dict(pk="CACHE", sk=key, value="existing")
    store.commit(sentinel)
    with pytest.raises(Conflict):
        invoke(isolated, eid, "replay_reviewed_facts")
    assert not store.get("NEWS", eid)
    assert store.get(replay.PK, replay.PREFIX + eid)["state"] != "READY"
    assert _receipts(store) == [sentinel]
    with pytest.raises(Hold):
        receipts.historical_funnel(desk, board)


@pytest.mark.parametrize("change", ["question", "question_issue"])
def test_original_question_and_issue_must_match_even_with_valid_article_binding(
    isolated, monkeypatch, change
):
    desk, board, sources = setup(isolated)
    (eid,) = replay.install(desk, board, sources[:1])
    calls = mock_services(isolated, monkeypatch)
    send = models.send_once

    def scripted(*args, **kwargs):
        reply = send(*args, **kwargs)
        if calls[-1] == "question" and change == "question_issue":
            reply.body["text"] = '{"bad":"shape"}'
        return reply

    monkeypatch.setattr(models, "send_once", scripted)
    invoke(isolated, eid)
    assert invoke(isolated, eid, "replay_reviewed_facts")["state"] == "READY"
    assert receipts.verified_funnel(desk, desk.admin())["ready"] == 1
    store = desk.store
    row = store.get("NEWS", eid)
    if change == "question":
        assert row["item"]["question"]
        row["item"]["question"] = None
    else:
        assert row["question_issue"]
        row["question_issue"] = "NO_TOPIC"
    # Model a corrupt original row, keeping revision and proof_binding intact.
    store.client.put_item(TableName=store.table, Item=pack(row))
    assert receipts.verified_funnel(desk, desk.admin())["ready"] == 0
    assert receipts.historical_funnel(desk, board)["arrived"] == 1


@pytest.mark.parametrize("change", ["fake", "cost", "request", "run", "hash", "stale"])
def test_unverified_quiz_never_counts_as_optional_omission(isolated, monkeypatch, change):
    desk, _, _, calls = _ready(isolated, monkeypatch)
    store = desk.store
    pk = "PROBE#" + str(replay.DAY)
    attempt = next(a for a in store.query(pk, "TRY#") if a["stage"] == "question")
    cache = store.get("CACHE", attempt["request_hash"])
    run = store.get(pk, "RUN#" + attempt["sk"].split("#")[1])
    if change == "fake":
        attempt["simulated"] = True
    elif change == "cost":
        attempt["actual_micro_usd"] = 0
    elif change == "run":
        run["status"] = "UNKNOWN"
    elif change == "request":
        # A matching pair of hashes from a different request is not evidence.
        attempt["request_hash"] = run["request_hash"] = cache["sk"] = "0" * 64
    elif change == "hash":
        cache["text"] += " "
    else:
        cache["expires_at"] = int(desk.now().timestamp())
    for row in (attempt, cache, run):
        # Corrupt the underlying values without altering normal revisions.
        store.client.put_item(TableName=store.table, Item=pack(row))
    assert receipts.verified_funnel(desk, desk.admin())["ready"] == 0
    assert not calls


def test_backfill_all_or_none_and_idempotent(isolated, monkeypatch):
    store, clock = isolated
    enqueue = Desk.enqueue

    def legacy(self, *args, related, **kwargs):
        return enqueue(self, *args, related=related[:1], **kwargs)

    monkeypatch.setattr(Desk, "enqueue", legacy)
    desk, board, ids, calls = _ready(isolated, monkeypatch, 5)
    articles = desk.admin()
    prior = [store.get("NEWS", eid) for eid in ids]
    jobs = [store.get(replay.PK, replay.PREFIX + eid) for eid in ids]
    backfill = receipts.backfill_arrivals
    assert backfill(desk, articles, board) == dict(verified=5, existing=0, created=0)
    with pytest.raises(Hold):
        backfill(desk, articles[1:], board, apply=True)
    with pytest.raises(Hold):
        backfill(desk, articles, "0" * 64, apply=True)
    assert not _receipts(store)
    transact = store.client.transact_write_items

    def concurrent_change(**kwargs):
        store.client.put_item(TableName=store.table, Item=pack(dict(prior[0], revision=2)))
        return transact(**kwargs)

    monkeypatch.setattr(store.client, "transact_write_items", concurrent_change)
    with pytest.raises(ClientError, match="TransactionCanceled"):
        backfill(desk, articles, board, apply=True)
    assert not _receipts(store)
    store.client.put_item(TableName=store.table, Item=pack(prior[0]))
    monkeypatch.setattr(store.client, "transact_write_items", transact)
    assert backfill(desk, articles, board, apply=True) == dict(verified=5, existing=0, created=5)
    original = _receipts(store)
    assert len(original) == 5
    assert backfill(desk, articles, board, apply=True) == dict(verified=5, existing=5, created=0)
    assert _receipts(store) == original
    assert prior == [store.get("NEWS", eid) for eid in ids]
    assert jobs == [store.get(replay.PK, replay.PREFIX + eid) for eid in ids]
    assert not calls
    clock.at = minute(replay.DAY, 6, 45)
    with pytest.raises(Hold):
        backfill(desk, articles, board, apply=True)
    assert receipts.historical_funnel(desk, board) == dict(total=50, arrived=5, target_met=True)
    store.commit(original[0])
    with pytest.raises(Hold):
        receipts.historical_funnel(desk, board)
    expire(store, clock.at, revoke=True)
    assert not _receipts(store)


def test_prior_selection_pool_is_explicit_and_never_transfers_to_generation(isolated, monkeypatch):
    enqueue = Desk.enqueue

    def legacy(self, *args, related, **kwargs):
        return enqueue(self, *args, related=related[:1], **kwargs)

    monkeypatch.setattr(Desk, "enqueue", legacy)
    desk, board, _, calls = _ready(isolated, monkeypatch)
    store = desk.store
    articles = desk.admin()
    attempts = list(store.query("PROBE#" + str(replay.DAY), "TRY#"))

    def change_pool(stage, cost_day):
        record = next(row for row in attempts if row["stage"] == stage)
        row = dict(record, pk=store.partition(record["pk"]), development=True, cost_day=cost_day)
        store.client.put_item(TableName=store.table, Item=pack(row))

    def verified():
        return receipts.backfill_arrivals(desk, articles, board, split_selection=True)["verified"]

    assert verified() == 0
    change_pool("select", "2026-12-22")
    assert receipts.backfill_arrivals(desk, articles, board)["verified"] == 0
    assert verified() == 1
    assert receipts.verified_funnel(desk, articles, split_selection=True)["ready"] == 1
    change_pool("select", "2026-12-23")
    assert verified() == 0
    change_pool("select", "2026-12-22")
    change_pool("article", "2026-12-22")
    assert verified() == 0
    assert not calls
