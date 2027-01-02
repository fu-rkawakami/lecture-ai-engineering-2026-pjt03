"""Stage 3a-1: owner STOP foundation, published takedown atomicity, emergency hide, and ID reuse prohibition."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from manual_case import RUN
from test_approval_target import A, B, decide, desk, move, prepare, publish
from test_damaged_issue import having, rewrite, without
from test_early_operations import isolated as isolated
from test_manual_visibility import DUE_DAY, END, NOW, _build_release_article
from test_operations import call, dispatch, mock_services, start, wake
from test_operations import env as env

from pjt03.adapters.dynamo import Conflict, pack, unpack
from pjt03.collection.feed import normalize
from pjt03.common.clock import millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.common.rehearsal import RETENTION
from pjt03.daily import followup, jobs
from pjt03.daily.approval import article_seal, proof_binding
from pjt03.daily.desk import Desk, minute
from pjt03.daily.read_model import (
    allowed_read_pk,
    article_stop_row,
    article_stop_sk,
    is_article_stopped,
    read_kind,
    read_pk,
    real_now_ms,
    source_stop_sk,
    stop_pk,
)
from pjt03.daily.recovery import resolve
from pjt03.daily.revision import edit
from pjt03.editorial.events import Announcement, Event, Story
from pjt03.operations import releases, runtime, shared_io
from pjt03.operations.owner_window import Window
from pjt03.reader.contract import ApiError

EVIDENCE = "e" * 64
OTHER_LEDGER = "f" * 32
OTHER_GRANT = "0" * 64


def raw_item(store, pk, sk):
    resp = store.client.get_item(
        TableName=store.table,
        Key=pack({"pk": pk, "sk": sk}),
        ConsistentRead=True,
    )
    return unpack(resp["Item"]) if resp.get("Item") else {}


def all_read_items(store):
    items = []
    req = {"TableName": store.table, "ConsistentRead": True}
    while True:
        resp = store.client.scan(**req)
        for raw in resp.get("Items", []):
            row = unpack(raw)
            if str(row.get("pk", "")).startswith("READ#"):
                items.append(row)
        if not resp.get("LastEvaluatedKey"):
            return items
        req["ExclusiveStartKey"] = resp["LastEvaluatedKey"]


def _setup_published(isolated, monkeypatch, *, pinned=True):
    prepare(isolated, monkeypatch, pinned=pinned)
    decide(isolated, "approve", A)
    decide(isolated, "approve", B)
    publish(isolated)


def test_scoped_allows_only_exact_pinned_owner_read_partitions(isolated, monkeypatch):
    prepare(isolated, monkeypatch, pinned=True)
    store = desk(isolated).store
    for kind in ("ISSUE", "NEWS", "STOP"):
        pk = read_pk(RUN, kind)
        assert store.partition(pk) == pk
        assert allowed_read_pk(pk, RUN)
        assert read_kind(pk) == kind

    bad_pks = [
        f"READ#{OTHER_LEDGER}#owner#STOP",
        f"READ#{RUN}#reader#STOP",
        f"READ#{RUN}#daily#STOP",
        f"READ#{RUN}#owner#GRANT",
        f"READ#{RUN}#owner#STOP#EXTRA",
        "READ#short#owner#STOP",
        f"READ#{RUN.upper()}#owner#STOP",
        "READ#",
    ]
    for bad in bad_pks:
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            store.partition(bad)
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            store.get(bad, article_stop_sk(A))
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            store.commit(dict(pk=bad, sk=article_stop_sk(A), stopped_at=millis(NOW)))

    # Pinned Window allows ONLY its own owner STOP partition; ISSUE/NEWS and other partitions fail.
    win = Window(isolated[0], RUN)
    assert win.partition(read_pk(RUN, "STOP")) == read_pk(RUN, "STOP")
    for forbidden_win_pk in (
        read_pk(RUN, "ISSUE"),
        read_pk(RUN, "NEWS"),
        f"READ#{OTHER_LEDGER}#owner#STOP",
        f"READ#{RUN}#reader#STOP",
    ):
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            win.partition(forbidden_win_pk)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        win.erase(
            "Delete",
            {
                "TableName": win.table,
                "Key": pack({"pk": read_pk(RUN, "STOP"), "sk": article_stop_sk(A)}),
            },
        )

    # Marker vs server ledger mismatch rejects READ#.
    tampered = dict(store.run.marker, ledger_id=OTHER_LEDGER)
    store.run.marker = tampered
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        store.partition(read_pk(RUN, "STOP"))
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        store.erase(
            "Delete",
            {
                "TableName": store.table,
                "Key": pack({"pk": read_pk(RUN, "ISSUE"), "sk": "2027-01-01"}),
            },
        )


def test_unpinned_scoped_rejects_all_read_partitions(isolated, monkeypatch):
    prepare(isolated, monkeypatch, pinned=False)
    store = desk(isolated).store
    assert stop_pk(store) is None
    win = Window(isolated[0], RUN)
    for kind in ("ISSUE", "NEWS", "STOP"):
        pk = read_pk(RUN, kind)
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            win.partition(pk)
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            store.partition(pk)
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            store.commit(dict(pk=pk, sk=article_stop_sk(A), stopped_at=millis(NOW)))
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            store.erase(
                "Delete",
                {"TableName": store.table, "Key": pack({"pk": pk, "sk": article_stop_sk(A)})},
            )


def test_stop_and_issue_never_get_ttl_and_stop_rejects_updates_extras_and_erase(
    isolated, monkeypatch
):
    prepare(isolated, monkeypatch, pinned=True)
    store = desk(isolated).store
    pk = stop_pk(store)
    assert pk == f"READ#{RUN}#owner#STOP"
    sk = article_stop_sk(A)
    ts = real_now_ms(store, NOW)

    # Extra fields, TTL fields, invalid sk, invalid stopped_at, or non-zero revision are rejected.
    bad_rows = [
        dict(pk=pk, sk=sk, stopped_at=ts, expires_at=1234567890),
        dict(pk=pk, sk=sk, stopped_at=ts, retention_until=1234567890),
        dict(pk=pk, sk=sk, stopped_at=ts, reason="no reason"),
        dict(pk=pk, sk=sk, stopped_at=ts, body="no body"),
        dict(pk=pk, sk=sk, stopped_at=True),
        dict(pk=pk, sk=sk, stopped_at=0),
        dict(pk=pk, sk=sk, stopped_at=-1),
        dict(pk=pk, sk=sk, stopped_at="100"),
        dict(pk=pk, sk="OTHER#" + A, stopped_at=ts),
        dict(pk=pk, sk="ARTICLE#   ", stopped_at=ts),
        dict(pk=pk, sk="SOURCE#not-hex", stopped_at=ts),
        dict(pk=pk, sk=sk, stopped_at=ts, revision=1),
    ]
    for bad in bad_rows:
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            store.commit(bad)

    # Valid ARTICLE# STOP persists strictly 4 attributes and no TTL.
    row = article_stop_row(store, A, ts)
    store.commit(row)
    saved = raw_item(store, pk, sk)
    assert set(saved) == {"pk", "sk", "revision", "stopped_at"}
    assert saved == dict(pk=pk, sk=sk, revision=1, stopped_at=ts)

    # SOURCE# STOP key helper also works with 64-hex digest.
    src_sk = source_stop_sk("1" * 64)
    store.commit(dict(pk=pk, sk=src_sk, stopped_at=ts))
    assert set(raw_item(store, pk, src_sk)) == {"pk", "sk", "revision", "stopped_at"}

    # Re-putting same STOP as new fails with Conflict; updating with revision=1 fails with Hold.
    with pytest.raises(Conflict):
        store.commit(article_stop_row(store, A, ts + 1000))
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        store.commit(dict(pk=pk, sk=sk, stopped_at=ts + 1000, revision=1))
    assert raw_item(store, pk, sk)["stopped_at"] == ts

    # Deleting or updating STOP or unauthorized READ# via Scoped.erase is forbidden.
    for kind in ("Delete", "Update"):
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            store.erase(kind, {"TableName": store.table, "Key": store.key(pk, sk)})
    for bad_pk in (
        f"READ#{OTHER_LEDGER}#owner#ISSUE",
        f"READ#{OTHER_LEDGER}#owner#NEWS",
        f"READ#{RUN}#reader#ISSUE",
        f"READ#{RUN}#owner#GRANT",
    ):
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            store.erase(
                "Delete",
                {"TableName": store.table, "Key": pack({"pk": bad_pk, "sk": str(DUE_DAY)})},
            )

    # ISSUE read-model partition gets no TTL, rejects explicit TTL fields, and forbids Scoped.erase.
    issue_pk = read_pk(RUN, "ISSUE")
    valid_issue_row = dict(
        pk=issue_pk,
        sk=str(DUE_DAY),
        at=ts,
        cutoff=ts,
        grant=desk(isolated).permit.grant,
        target=store.target,
        ids=[],
        seals=[],
        first_revisions=[],
        pending=0,
        candidates=0,
        stale=0,
        carry=0,
        partial=False,
        publication_snapshot=dict(version=2, approved_at_cutoff=0, publishable_at_release=0),
    )
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        store.commit(dict(valid_issue_row, expires_at=1234567890))
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        store.commit(dict(valid_issue_row, retention_until=1234567890))
    store.commit(valid_issue_row)
    issue_raw = raw_item(store, issue_pk, str(DUE_DAY))
    assert "expires_at" not in issue_raw
    assert "retention_until" not in issue_raw
    assert "sim_expires" not in issue_raw
    for kind in ("Delete", "Update"):
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            store.erase(kind, {"TableName": store.table, "Key": store.key(issue_pk, str(DUE_DAY))})

    # STOP outlives 30-day material retention.
    isolated[1].at = NOW + RETENTION + timedelta(days=5)
    fresh = desk(isolated).store
    assert is_article_stopped(fresh, A)
    assert fresh.get(pk, sk) == saved


@pytest.mark.parametrize("path", ["decide", "revoke", "recovery"])
def test_published_takedown_writes_immutable_real_time_stop_in_all_three_paths(
    isolated, monkeypatch, path
):
    _setup_published(isolated, monkeypatch, pinned=True)
    # Real clock is distinct from business clock (DUE_DAY 07:05).
    real_hide_at = NOW + timedelta(minutes=17)
    isolated[1].at = real_hide_at
    expected_stop_ms = millis(real_hide_at)

    d = desk(isolated)
    sim_ms = millis(d.now())
    assert expected_stop_ms != sim_ms
    rev = d.store.get("NEWS", A)["revision"]

    # Spy on transact_write_items to confirm Scoped._extra_checks() has zero duplicate keys.
    seen_txs = []
    orig_transact = d.store.client.transact_write_items

    def spy_transact(**kwargs):
        keys = []
        for item in kwargs["TransactItems"]:
            op = next(iter(item.values()))
            k = op.get("Key") or {"pk": op["Item"]["pk"], "sk": op["Item"]["sk"]}
            keys.append((op["TableName"], k["pk"]["S"], k["sk"]["S"]))
        assert len(keys) == len(set(keys)), f"Duplicate keys in transaction: {keys}"
        seen_txs.append(keys)
        return orig_transact(**kwargs)

    monkeypatch.setattr(d.store.client, "transact_write_items", spy_transact)

    if path == "decide":
        d.decide(A, rev, "hide", "架空の取り下げ", confirmed=True)
    elif path == "revoke":
        releases.revoke(d, A, rev)
    else:
        resolve(
            d.store,
            d.now(),
            dict(action="hide", id=A, revision=rev, evidence=EVIDENCE),
        )

    assert len(seen_txs) == 1
    assert d.store.get("NEWS", A)["state"] == "HIDDEN"
    stop_row = raw_item(d.store, f"READ#{RUN}#owner#STOP", f"ARTICLE#{A}")
    assert set(stop_row) == {"pk", "sk", "revision", "stopped_at"}
    assert stop_row["revision"] == 1
    assert stop_row["stopped_at"] == expected_stop_ms
    # B is unaffected and has no STOP row.
    assert not raw_item(d.store, f"READ#{RUN}#owner#STOP", f"ARTICLE#{B}")
    assert [i["entry_id"] for i in call(isolated, "v1/news")["items"]] == [B]

    # Retry after advancing real clock fails and never mutates stopped_at.
    isolated[1].at = real_hide_at + timedelta(hours=1)
    d2 = desk(isolated)
    with pytest.raises((Hold, Conflict)):
        if path == "decide":
            d2.decide(A, rev, "hide", "再実行", confirmed=True)
        elif path == "revoke":
            releases.revoke(d2, A, rev)
        else:
            resolve(d2.store, d2.now(), dict(action="hide", id=A, revision=rev, evidence=EVIDENCE))
    assert (
        raw_item(d2.store, f"READ#{RUN}#owner#STOP", f"ARTICLE#{A}")["stopped_at"]
        == expected_stop_ms
    )


@pytest.mark.parametrize("path", ["decide", "revoke", "recovery"])
def test_approved_unpublished_takedown_writes_no_stop_in_all_three_paths(
    isolated, monkeypatch, path
):
    prepare(isolated, monkeypatch, pinned=True)
    decide(isolated, "approve", A)
    d = desk(isolated)
    rev = d.store.get("NEWS", A)["revision"]
    assert d.store.get("NEWS", A)["state"] == "APPROVED"

    if path == "decide":
        d.decide(A, rev, "hide", "未掲載取り下げ", confirmed=True)
    elif path == "revoke":
        releases.revoke(d, A, rev)
    else:
        resolve(d.store, d.now(), dict(action="hide", id=A, revision=rev, evidence=EVIDENCE))

    assert d.store.get("NEWS", A)["state"] == "HIDDEN"
    assert all_read_items(d.store) == []


def test_unpinned_takedown_writes_no_stop(isolated, monkeypatch):
    # Unpinned manual run: none of the takedown paths writes STOP.
    _setup_published(isolated, monkeypatch, pinned=False)
    d = desk(isolated)
    d.decide(A, d.store.get("NEWS", A)["revision"], "hide", "固定前取り下げ", confirmed=True)
    resolve(
        d.store,
        d.now(),
        dict(action="hide", id=B, revision=d.store.get("NEWS", B)["revision"], evidence=EVIDENCE),
    )
    assert d.store.get("NEWS", A)["state"] == "HIDDEN"
    assert d.store.get("NEWS", B)["state"] == "HIDDEN"
    assert all_read_items(d.store) == []


def test_daily_takedown_writes_no_stop(env, monkeypatch):
    # Normal daily ledger: hide and recovery write no STOP.
    mock_services(env, monkeypatch)
    start(env)
    assert wake(env) == "DONE"
    (draft,) = call(env, "admin/desk")["articles"]
    env_desk = Desk(*env, runtime.active(env[0], env[1].now()))
    env_desk.decide(
        draft["id"],
        env[0].get("NEWS", draft["id"])["revision"],
        "approve",
        "承認",
        confirmed=True,
        confirmed_article_format="legacy",
    )
    env[1].at = minute(env[1].now().date(), 7, 5)
    env_desk.publish()
    resolve(
        env[0],
        env[1].now(),
        dict(
            action="hide",
            id=draft["id"],
            revision=env[0].get("NEWS", draft["id"])["revision"],
            evidence=EVIDENCE,
        ),
    )
    assert env[0].get("NEWS", draft["id"])["state"] == "HIDDEN"
    assert all_read_items(env[0]) == []


def test_publish_and_hide_race_allows_only_one_winner(isolated, monkeypatch):
    prepare(isolated, monkeypatch, pinned=True)
    decide(isolated, "approve", A)
    move(isolated, 7, 5)
    d_pub = desk(isolated)
    d_hide = desk(isolated)
    approved_rev = d_hide.store.get("NEWS", A)["revision"]

    # Publish wins first; stale hide with APPROVED revision fails.
    d_pub.publish()
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        d_hide.decide(A, approved_rev, "hide", "競合取り下げ", confirmed=True)
    assert not raw_item(d_pub.store, f"READ#{RUN}#owner#STOP", f"ARTICLE#{A}")

    # Re-reading PUBLISHED revision then succeeds and writes STOP atomically.
    pub_rev = d_pub.store.get("NEWS", A)["revision"]
    d_hide.decide(A, pub_rev, "hide", "再読込後取り下げ", confirmed=True)
    assert d_pub.store.get("NEWS", A)["state"] == "HIDDEN"
    assert raw_item(d_pub.store, f"READ#{RUN}#owner#STOP", f"ARTICLE#{A}")["revision"] == 1


def test_hide_wins_publish_race_without_creating_stop(isolated, monkeypatch):
    prepare(isolated, monkeypatch, pinned=True)
    decide(isolated, "approve", A)
    move(isolated, 7, 5)
    d_pub = desk(isolated)
    d_hide = desk(isolated)
    approved_rev = d_hide.store.get("NEWS", A)["revision"]

    # Intercept publish right before transact_write_items so hide wins the CAS on NEWS/A.
    orig = d_pub.store.client.transact_write_items
    raced = False

    def race_once(**kwargs):
        nonlocal raced
        if not raced:
            raced = True
            d_hide.decide(A, approved_rev, "hide", "先行取り下げ", confirmed=True)
        return orig(**kwargs)

    monkeypatch.setattr(d_pub.store.client, "transact_write_items", race_once)
    with pytest.raises(Conflict):
        d_pub.publish()
    assert d_hide.store.get("NEWS", A)["state"] == "HIDDEN"
    assert all_read_items(d_hide.store) == []
    assert not d_pub.store.get("ISSUE", str(DUE_DAY))


def test_stop_read_is_strongly_consistent_and_only_after_permission_checks(isolated, monkeypatch):
    _setup_published(isolated, monkeypatch, pinned=True)
    d = desk(isolated)
    stop_reads = []
    news_reads = []
    orig_get = d.store.client.get_item

    def spy_get(**kwargs):
        pk = kwargs["Key"]["pk"]["S"]
        if pk.endswith("#STOP"):
            stop_reads.append(kwargs)
        elif pk.endswith("#NEWS") and pk.startswith("READ#"):
            news_reads.append(kwargs)
        return orig_get(**kwargs)

    monkeypatch.setattr(d.store.client, "get_item", spy_get)
    # Valid article triggers ConsistentRead=True lookup on READ#NEWS (body + #Q physical check) and STOP.
    assert d.publication(A)[0]["id"] == A
    assert len(news_reads) == 2 and all(r["ConsistentRead"] is True for r in news_reads)
    assert len(stop_reads) == 1
    assert stop_reads[0]["ConsistentRead"] is True
    assert stop_reads[0]["Key"]["pk"]["S"] == f"READ#{RUN}#owner#STOP"
    assert stop_reads[0]["Key"]["sk"]["S"] == f"ARTICLE#{A}"

    # Corrupt seal on READ#NEWS/A -> denied BEFORE reading STOP.
    stop_reads.clear()
    from pjt03.daily.read_model import read_news_sk

    a_rev = d.store.get("NEWS", A)["published_revision"]
    body_sk = read_news_sk(A, a_rev, question=False)
    news_pk = read_pk(RUN, "NEWS")
    tampered = dict(raw_item(d.store, news_pk, body_sk), seal="0" * 64)
    d.store.client.put_item(TableName=d.store.table, Item=pack(tampered))
    with pytest.raises(Hold, match="UNAVAILABLE"):
        d.publication(A)
    assert stop_reads == []


@pytest.mark.parametrize("path", ["decide", "revoke", "recovery"])
def test_existing_stop_allows_hiding_published_row_without_mutating_stop(
    isolated, monkeypatch, path
):
    _setup_published(isolated, monkeypatch, pinned=True)
    first_ts = millis(NOW + timedelta(minutes=5))
    isolated[1].at = NOW + timedelta(minutes=5)
    d = desk(isolated)
    d.store.commit(article_stop_row(d.store, A, first_ts))

    # Question scheduling is blocked for a stopped article while still PUBLISHED.
    assert d._question_day(d.store.get("NEWS", A), d.now()) is None
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        d.decide(
            A, d.store.get("NEWS", A)["revision"], "approve_question", "設問追加", confirmed=True
        )

    # Advance real clock; hiding a PUBLISHED row when STOP already exists must succeed by
    # checking unchanged=(stop_pk, stop_sk, rev) instead of overwriting STOP.
    isolated[1].at = NOW + timedelta(hours=2)
    d2 = desk(isolated)
    rev = d2.store.get("NEWS", A)["revision"]
    seen_txs = []
    orig_transact = d2.store.client.transact_write_items

    def spy_transact(**kwargs):
        seen_txs.append(kwargs["TransactItems"])
        return orig_transact(**kwargs)

    monkeypatch.setattr(d2.store.client, "transact_write_items", spy_transact)
    if path == "decide":
        d2.decide(A, rev, "hide", "既存STOP時の取り下げ", confirmed=True)
    elif path == "revoke":
        releases.revoke(d2, A, rev)
    else:
        resolve(d2.store, d2.now(), dict(action="hide", id=A, revision=rev, evidence=EVIDENCE))

    assert d2.store.get("NEWS", A)["state"] == "HIDDEN"
    stop_row = raw_item(d2.store, f"READ#{RUN}#owner#STOP", f"ARTICLE#{A}")
    assert stop_row == dict(
        pk=f"READ#{RUN}#owner#STOP", sk=f"ARTICLE#{A}", revision=1, stopped_at=first_ts
    )
    assert len(seen_txs) == 1
    tx = seen_txs[0]
    stop_checks = [
        item["ConditionCheck"]
        for item in tx
        if "ConditionCheck" in item
        and item["ConditionCheck"]["Key"]["pk"]["S"] == f"READ#{RUN}#owner#STOP"
        and item["ConditionCheck"]["Key"]["sk"]["S"] == f"ARTICLE#{A}"
    ]
    stop_puts = [
        item["Put"]
        for item in tx
        if "Put" in item and item["Put"]["Item"]["pk"]["S"] == f"READ#{RUN}#owner#STOP"
    ]
    assert len(stop_checks) == 1
    assert stop_puts == []


DAMAGE_CASES = [
    ("missing_grant", without("grant"), ["grant"]),
    ("empty_grant", having(grant=""), ["grant"]),
    ("int_grant", having(grant=7), ["grant"]),
    ("missing_seal", without("seal"), ["seal"]),
    ("empty_seal", having(seal=""), ["seal"]),
    (
        "missing_both",
        lambda r: {k: v for k, v in r.items() if k not in ("grant", "seal")},
        ["grant", "seal"],
    ),
    ("missing_pub_rev", without("published_revision"), []),
    ("missing_rank", without("rank"), []),
    ("missing_listed", without("listed"), []),
]


@pytest.mark.parametrize("name,damage,expected_missing", DAMAGE_CASES)
def test_emergency_hide_succeeds_for_damaged_published_row_and_creates_stop(
    isolated, monkeypatch, name, damage, expected_missing
):
    _setup_published(isolated, monkeypatch, pinned=True)
    real_at = NOW + timedelta(minutes=23)
    isolated[1].at = real_at
    d = desk(isolated)
    rewrite(d.store, "NEWS", A, damage)
    damaged = d.store.get("NEWS", A)
    rev = damaged["revision"]

    # Normal direct decision and release revoke remain strict when grant is missing/invalid.
    if "grant" in expected_missing:
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            d.decide(A, rev, "hide", "通常操作", confirmed=True)
        with pytest.raises(Hold, match="REVISION_MISMATCH"):
            releases.revoke(d, A, rev)

    # Emergency takedown with 64-hex evidence + id + exact revision succeeds and writes STOP.
    res = resolve(d.store, d.now(), dict(action="hide", id=A, revision=rev, evidence=EVIDENCE))
    assert res["state"] == "RESOLVED"

    after = d.store.get("NEWS", A)
    assert after["state"] == "HIDDEN"
    # Never backfill missing grant or seal onto NEWS.
    for field in expected_missing:
        assert after.get(field) == damaged.get(field)

    # DECISION log omits missing grant/seal and records missing_fields only when absent.
    log = d.store.get(f"DECISION#{A}", f"V#{rev}")
    assert log["action"] == "hide"
    assert log["evidence"] == EVIDENCE
    for field in expected_missing:
        assert field not in log
    if expected_missing:
        assert log["missing_fields"] == expected_missing
    else:
        assert "missing_fields" not in log

    # STOP is created atomically with real clock ms and strictly 4 attributes.
    stop_row = raw_item(d.store, f"READ#{RUN}#owner#STOP", f"ARTICLE#{A}")
    assert set(stop_row) == {"pk", "sk", "revision", "stopped_at"}
    assert stop_row["stopped_at"] == millis(real_at)
    # B remains untouched and visible.
    assert [i["entry_id"] for i in call(isolated, "v1/news")["items"]] == [B]


def test_emergency_hide_rejects_foreign_grant_and_invalid_receipts(isolated, monkeypatch):
    _setup_published(isolated, monkeypatch, pinned=True)
    d = desk(isolated)
    rewrite(d.store, "NEWS", A, having(grant=OTHER_GRANT))
    rev = d.store.get("NEWS", A)["revision"]

    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        resolve(d.store, d.now(), dict(action="hide", id=A, revision=rev, evidence=EVIDENCE))
    assert d.store.get("NEWS", A)["state"] == "PUBLISHED"
    assert not raw_item(d.store, f"READ#{RUN}#owner#STOP", f"ARTICLE#{A}")

    # Invalid receipt cases on valid row B.
    b_rev = d.store.get("NEWS", B)["revision"]
    for bad in (
        dict(action="hide", id=B, revision=b_rev, evidence="bad"),
        dict(action="hide", id=B, revision=b_rev + 1, evidence=EVIDENCE),
        dict(action="hide", id="   ", revision=b_rev, evidence=EVIDENCE),
    ):
        with pytest.raises(Hold):
            resolve(d.store, d.now(), bad)
    assert d.store.get("NEWS", B)["state"] == "PUBLISHED"
    assert not raw_item(d.store, f"READ#{RUN}#owner#STOP", f"ARTICLE#{B}")


def test_reader_blocks_stopped_article_even_if_edit_row_remains_published(isolated, monkeypatch):
    _setup_published(isolated, monkeypatch, pinned=True)
    d = desk(isolated)
    # Write STOP directly while leaving NEWS/A as PUBLISHED.
    d.store.commit(article_stop_row(d.store, A, real_now_ms(d.store, NOW)))
    assert d.store.get("NEWS", A)["state"] == "PUBLISHED"

    listing = call(isolated, "v1/news")
    assert [i["entry_id"] for i in listing["items"]] == [B]
    assert listing["status"] == "PUBLISHED"

    with pytest.raises((ApiError, Hold)):
        dispatch(isolated, f"v1/news/{A}")
    with pytest.raises((ApiError, Hold)):
        dispatch(isolated, f"v1/news/{A}/interest", {})
    with pytest.raises(Hold, match="UNAVAILABLE"):
        desk(isolated).publication(A)

    # Stop B too -> listing is empty and status is WITHHELD (not EMPTY).
    d.store.commit(article_stop_row(d.store, B, real_now_ms(d.store, NOW)))
    listing2 = call(isolated, "v1/news")
    assert listing2["items"] == []
    assert listing2["status"] == "WITHHELD"


def test_absent_stop_never_bypasses_missing_permission_or_invalid_approval(isolated, monkeypatch):
    _setup_published(isolated, monkeypatch, pinned=True)
    d = desk(isolated)
    assert not is_article_stopped(d.store, A)
    from pjt03.daily.read_model import read_news_sk

    news_pk = read_pk(RUN, "NEWS")
    a_sk = read_news_sk(A, d.store.get("NEWS", A)["published_revision"], question=False)
    b_sk = read_news_sk(B, d.store.get("NEWS", B)["published_revision"], question=False)

    # Corrupt seal on READ#NEWS -> denied even though STOP is absent (and never falls back to SIM#NEWS).
    a_raw = dict(raw_item(d.store, news_pk, a_sk), seal="0" * 64)
    d.store.client.put_item(TableName=d.store.table, Item=pack(a_raw))
    with pytest.raises(Hold, match="UNAVAILABLE"):
        desk(isolated).publication(A)
    assert [i["entry_id"] for i in call(isolated, "v1/news")["items"]] == [B]

    # Missing grant on READ#NEWS -> denied even though STOP is absent.
    b_raw = without("grant")(raw_item(d.store, news_pk, b_sk))
    d.store.client.put_item(TableName=d.store.table, Item=pack(b_raw))
    with pytest.raises(Hold, match="UNAVAILABLE"):
        desk(isolated).publication(B)
    assert call(isolated, "v1/news")["items"] == []


def test_stopped_article_id_cannot_be_re_enqueued_approved_edited_or_published(
    isolated, monkeypatch
):
    _setup_published(isolated, monkeypatch, pinned=True)
    d = desk(isolated)
    d.decide(A, d.store.get("NEWS", A)["revision"], "hide", "取り下げ", confirmed=True)
    assert is_article_stopped(d.store, A)

    # 1. Re-enqueuing the same event_id is rejected even if NEWS were missing.
    story = Story(
        "https://arxiv.org/abs/2601.00001v1",
        "Synthetic Paper",
        millis(NOW),
        "2601.00001v1",
        ("fact 1",),
        Announcement("arXiv", "2601.00001", DUE_DAY, "2601.00001v1", ""),
        SimpleNamespace(source_id="arxiv"),
        "h",
    )
    event = Event(A, (story,))
    record = dict(
        event_id=A,
        status="DRAFT",
        selection=dict(primary=1, relation="direct", strength="high", reason="r", deadline=None),
        article=dict(title="t", summary="s", explanation="e", focus="f", discussion="d"),
        proof=dict(reference="ref", claims=[]),
    )
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        d.enqueue(DUE_DAY, event, record)

    # 2. Even if a valid, otherwise-approvable/editable paper row with stopped ID A
    #    were re-inserted, decide(approve), revision.edit, and publish all reject it.
    #    A twin row with non-stopped ID C proves the row itself is valid for edit & approve.
    next_day = DUE_DAY + timedelta(days=1)
    move(isolated, 6, 0, next_day)
    d2 = desk(isolated)
    setup = d2.store.get("SETUP", "READY")
    base_row = _build_release_article(
        A, grant=setup["grant"], plan=setup["discovery_plan"], state="READY"
    )
    paper_base = {k: v for k, v in base_row.items() if k != "release"}
    paper_base["due"] = next_day.isoformat()
    paper_base["review_until"] = millis(minute(next_day, 7, 15)) // 1000
    paper_base["published_at"] = millis(minute(DUE_DAY, 20, 0))
    paper_base["item"] = dict(
        paper_base["item"],
        url="https://arxiv.org/abs/2601.00001v1",
        source="arXiv",
        question=None,
    )
    paper_base["evidence"] = dict(paper_base["evidence"], source_version="2601.00001v1")
    paper_base["selection"] = dict(
        primary=1,
        related=[],
        topic="評価と運用",
        nearest_topic=None,
        relation="評価手法の運用適用",
        strength="強",
        reason="架空の理由",
        evidence=[],
        condition=None,
        deadline=None,
        deadline_evidence=None,
        proximity=None,
    )
    paper_base["retention_until"] = int((NOW + RETENTION).timestamp())

    def put_paper(arxiv_base, rev):
        ident = digest(encoded(("source", f"https://arxiv.org/abs/{arxiv_base}")))
        ver = f"{arxiv_base}v1"
        r = dict(
            paper_base,
            sk=ident,
            item=dict(paper_base["item"], id=ident, url=f"https://arxiv.org/abs/{ver}"),
            evidence=dict(paper_base["evidence"], source_version=ver),
            description_hash=digest(normalize("\n".join(paper_base["evidence"]["facts"])).encode()),
            revision=rev,
        )
        r["proof_binding"] = proof_binding(r)
        d2.store.client.put_item(
            TableName=d2.store.table,
            Item=pack(dict(r, pk=d2.store.partition("NEWS"), expires_at=r["retention_until"])),
        )
        return ident, r

    stopped_paper_id, a_paper = put_paper("2601.00001", 1)
    c_id, c_paper = put_paper("2601.00002", 1)
    c2_id, c2_paper = put_paper("2601.00003", 1)
    d2.store.commit(article_stop_row(d2.store, stopped_paper_id, real_now_ms(d2.store, NOW)))

    # Control: non-stopped paper IDs can be edited and approved.
    from pjt03.daily.revision import fields_for

    edit_vals = {k: c_paper["item"][k] for k in fields_for(c_paper["item"])}
    edit_vals["title"] = edit_vals["title"] + "（更新）"
    edit(d2, c_id, c_paper["revision"], "article", edit_vals, "対照編集")
    assert d2.store.get("NEWS", c_id)["state"] == "RECHECK"
    d2.decide(
        c2_id,
        c2_paper["revision"],
        "approve",
        "対照承認",
        confirmed=True,
        confirmed_article_format="legacy",
    )
    assert d2.store.get("NEWS", c2_id)["state"] == "APPROVED"

    # Stopped paper ID is rejected by both decide(approve) and revision.edit.
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        d2.decide(
            stopped_paper_id,
            a_paper["revision"],
            "approve",
            "再承認",
            confirmed=True,
            confirmed_article_format="legacy",
        )
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        edit(d2, stopped_paper_id, a_paper["revision"], "article", edit_vals, "編集")

    # Approved row with stopped ID is skipped by publish() while other approved rows publish cleanly;
    # direct _commit() with a stopped NEWS row raises Conflict (allowing retry).
    move(isolated, 7, 5, next_day)
    d3 = desk(isolated)
    approved = dict(
        a_paper,
        state="APPROVED",
        approved_at=millis(minute(next_day, 6, 30)),
        approval=dict(
            target=d3.target,
            first=next_day.isoformat(),
            last=next_day.isoformat(),
            at=millis(NOW),
            until=millis(END),
        ),
    )
    approved.pop("proof_binding", None)
    approved["seal"] = article_seal(approved)
    d3.store.client.put_item(
        TableName=d3.store.table,
        Item=pack(
            dict(approved, pk=d3.store.partition("NEWS"), expires_at=approved["retention_until"])
        ),
    )
    # Direct _commit with stopped row raises Conflict (not Hold), enabling retry.
    night = d3.store.get("NIGHT", next_day.isoformat())
    bad_issue, bad_changes = d3.select([approved], night, d3.now(), d3.publication_limit(next_day))
    with pytest.raises(Conflict):
        d3._commit(bad_issue, *bad_changes)

    # Normal publish excludes stopped_paper_id and publishes c2_id cleanly.
    issue = d3.publish()
    assert issue["ids"] == [c2_id]
    assert d3.store.get("NEWS", c2_id)["state"] == "PUBLISHED"
    assert d3.store.get("NEWS", stopped_paper_id)["state"] == "APPROVED"


def test_publish_retries_on_concurrent_withdrawal_of_question_scheduled_article(
    isolated, monkeypatch
):
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    decide(isolated, "approve", A)
    publish(isolated)
    # Schedule A's question for next_day during the 07:00-07:15 window.
    decide(isolated, "approve_question", A)
    assert "question_approval" in desk(isolated).store.get("NEWS", A)

    # Prepare a Day-2 draft B2 approved before Day-2 morning publish.
    next_day = DUE_DAY + timedelta(days=1)
    move(isolated, 6, 0, next_day)
    d_prep = desk(isolated)
    setup = d_prep.store.get("SETUP", "READY")
    b2 = _build_release_article(
        B, grant=setup["grant"], plan=setup["discovery_plan"], state="READY"
    )
    b2 = {k: v for k, v in b2.items() if k != "release"}
    b2["due"] = next_day.isoformat()
    b2["review_until"] = millis(minute(next_day, 7, 15)) // 1000
    b2["published_at"] = millis(minute(DUE_DAY, 20, 0))
    b2["revision"] = d_prep.store.get("NEWS", B)["revision"] + 1
    b2["retention_until"] = int((NOW + RETENTION).timestamp())
    b2["proof_binding"] = proof_binding(b2)
    d_prep.store.client.put_item(
        TableName=d_prep.store.table,
        Item=pack(dict(b2, pk=d_prep.store.partition("NEWS"), expires_at=b2["retention_until"])),
    )
    decide(isolated, "approve", B, version=b2["revision"])

    move(isolated, 7, 5, next_day)
    d = desk(isolated)

    # Between found() and _commit(), another operator hides A (writing HIDDEN + STOP).
    orig_commit = Desk._commit
    raced = False

    def race_before_commit(self, *rows, **kw):
        nonlocal raced
        if not raced and rows and rows[0]["pk"] == "ISSUE":
            raced = True
            d_hide = desk(isolated)
            d_hide.decide(
                A,
                d_hide.store.get("NEWS", A)["revision"],
                "hide",
                "掲載中取り下げ競合",
                confirmed=True,
            )
        return orig_commit(self, *rows, **kw)

    monkeypatch.setattr(Desk, "_commit", race_before_commit)
    store, sim, permit = d.store, d.clock, d.permit
    with shared_io.isolated(store, sim, None):
        result = jobs.tick(store, sim, permit)
    assert raced is True
    assert result["state"] == "PUBLISHED"
    assert result["published"] == 1
    issue = store.get("ISSUE", next_day.isoformat())
    assert issue["ids"] == [B]
    assert "question_updates" not in issue
    assert store.get("NEWS", A)["state"] == "HIDDEN"
    assert is_article_stopped(store, A)


def test_followup_refill_skips_stopped_article_without_ai_call(isolated, monkeypatch):
    prepare(isolated, monkeypatch, pinned=True)
    decide(isolated, "approve", A)
    decide(isolated, "reject", B)
    publish(isolated)
    d = desk(isolated)
    d.decide(A, d.store.get("NEWS", A)["revision"], "hide", "取り下げ", confirmed=True)
    assert is_article_stopped(d.store, A)

    # Place a stopped ID (not currently in NEWS, e.g. expired) into SPARES#<day>.
    stopped_id = "9" * 64
    d.store.commit(article_stop_row(d.store, stopped_id, real_now_ms(d.store, NOW)))
    spares_key = f"SPARES#{DUE_DAY}"
    d.store.commit(
        dict(
            pk="CACHE",
            sk=spares_key,
            grant=d.permit.grant,
            expires_at=millis(minute(DUE_DAY, 23, 59)) // 1000,
            entries=[dict(sk=stopped_id, due=str(DUE_DAY))],
        )
    )
    ai_calls = []
    monkeypatch.setattr(
        followup,
        "_generate",
        lambda *a, **kw: ai_calls.append((a, kw)),
    )
    assert followup._refill(d, DUE_DAY, d.rows()) is None
    assert ai_calls == []
    assert d.store.get("CACHE", spares_key)["entries"] == []


def test_expired_news_row_cannot_be_overwritten_while_expired_op_can(isolated, monkeypatch):
    prepare(isolated, monkeypatch, pinned=True)
    d = desk(isolated)
    store = d.store
    short_end = int((NOW + timedelta(hours=1)).timestamp())
    store.commit(dict(pk="OP", sk="op-expired", expires_at=short_end))

    # Expire both NEWS/A (30d retention) and OP/op-expired.
    isolated[1].at = NOW + RETENTION + timedelta(minutes=1)
    fresh = desk(isolated).store
    assert not fresh.get("NEWS", A)
    assert not fresh.get("OP", "op-expired")

    # Overwriting expired NEWS with same ID is forbidden.
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        fresh.commit(dict(pk="NEWS", sk=A, grant=d.permit.grant))

    # Replacing expired OP remains allowed.
    later = int((isolated[1].now() + timedelta(hours=1)).timestamp())
    fresh.commit(dict(pk="OP", sk="op-expired", expires_at=later))
    assert fresh.get("OP", "op-expired")["revision"] == 2
