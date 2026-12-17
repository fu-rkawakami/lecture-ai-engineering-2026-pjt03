"""Only synthetic, pre-observation papers are used here."""

import json
from datetime import datetime

import pytest
from test_operations import call
from test_operations import env as ops_env  # noqa: F401
from test_paper_pilot import env as batch_env  # noqa: F401
from test_paper_pilot import papers

from pjt03.common.clock import JST
from pjt03.common.config import Hold
from pjt03.operations.preview import PK, STOP, snapshot
from pjt03.reader.contract import ApiError


@pytest.fixture
def staged(request, monkeypatch):
    local_ops = request.getfixturevalue("ops_env")
    local_batch = request.getfixturevalue("batch_env")
    monkeypatch.setenv("LIVE_ENABLED", "false")
    report = json.loads(json.dumps(local_batch.invoke()))
    with pytest.raises(Hold):
        snapshot(papers(), report)
    drafts = [r for r in report["rows"] if "question" in r]
    drafts[-1].pop("question")
    row = snapshot(papers(), report)
    store, clock = local_ops
    clock.at = datetime(2026, 12, 15, 18, tzinfo=JST)
    store.commit(row)
    return local_ops


def test_private_preview(staged):
    store, clock = staged
    prefix = "admin/pilot/"
    assert call(staged, prefix + "status") == dict(until=STOP)
    for name in ("desk", "pilot/status", "pilot/news"):
        with pytest.raises(ApiError) as denied:
            call(staged, "admin/" + name, user="reader")
        assert denied.value.status == 403
    with pytest.raises((Hold, KeyError)):
        call(staged, "v1/news", user="reader")
    page = call(staged, prefix + "news")
    assert len(page["items"]) == 2 and page["status"] == "PENDING"
    article, other = call(staged, "admin/desk")["articles"]
    assert article["state"] == "PREVIEW" and article["facts"] and not article["editable"]
    path = prefix + "news/" + article["id"]
    detail = call(staged, path)
    assert "facts" not in detail and "solution" not in detail and "event_token" not in detail
    sub = dict(
        entry_id=article["id"],
        entry_version=detail["article"]["entry_version"],
        question_version=detail["question"]["question_version"],
        operation_id=detail["operation"]["operation_id"],
        choice=0,
        reason=1,
    )
    url = prefix + "practice/" + detail["question"]["question_id"] + "/answers"
    with pytest.raises(ApiError) as missing:
        call(staged, url, dict(sub, operation_id="a" * 32))
    assert missing.value.status == 409
    assert "solution" in call(staged, url, sub)
    assert not list(store.query("STATS", ""))
    d = dict(id=article["id"], version=1, action="verify", reason="出典を照合", confirmed=True)
    for bad in (dict(d, confirmed=False), dict(d, action="approve_both")):
        with pytest.raises(Hold):
            call(staged, prefix + "decision", bad)
    call(staged, prefix + "decision", d)
    assert call(staged, "admin/desk")["articles"][0]["state"] == "VERIFIED"
    with pytest.raises(Hold):
        call(staged, prefix + "decision", dict(d, action="remove"))
    call(staged, prefix + "decision", dict(d, version=2, action="remove"))
    for path2, body in ((path, None), (url, sub)):
        with pytest.raises(ApiError) as err:
            call(staged, path2, body)
        assert err.value.status == 404
    assert [x["entry_id"] for x in call(staged, prefix + "news")["items"]] == [other["id"]]
    assert not any(list(store.query(p, "")) for p in ("NEWS", "ISSUE", "SETUP", "OP", "STATS"))
    assert all(r["expires_at"] <= STOP for r in store.query(PK, ""))
    clock.at = datetime.fromtimestamp(STOP, JST)
    assert call(staged, prefix + "status") == dict(until=None)
    assert not call(staged, "admin/desk")["articles"]
    with pytest.raises(ApiError):
        call(staged, prefix + "news")


def test_only_while_isolated(staged, monkeypatch):
    store, _ = staged
    for k, v in (("LIVE_ENABLED", "true"), ("OWNER_SUB", "someone_else")):
        with monkeypatch.context() as m:
            m.setenv(k, v)
            assert (
                call(
                    staged,
                    "admin/pilot/status",
                    user="someone_else" if k == "OWNER_SUB" else "owner",
                )["until"]
                is None
            )
    row = store.get(PK, "PAIR")
    row["data"]["selected"][0]["row"]["article"]["title"] = "改変"
    store.commit(row)
    with pytest.raises(Hold):
        call(staged, "admin/pilot/news")
    assert call(staged, "admin/pilot/status")["until"] is None
    assert not call(staged, "admin/desk")["articles"]
    store.commit(dict(pk="SETUP", sk="READY"))
    assert call(staged, "admin/pilot/status")["until"] is None


def test_december_reads_legacy_archive_only(staged, monkeypatch):
    from pjt03.adapters.dynamo import Store
    from pjt03.common.config import OperationsLedger, PreviewArchive
    from pjt03.daily import early

    daily, clock = staged
    db = daily.client
    db.create_table(
        TableName=PreviewArchive.table,
        KeySchema=[dict(AttributeName=k, KeyType=t) for k, t in (("pk", "HASH"), ("sk", "RANGE"))],
        AttributeDefinitions=[dict(AttributeName=k, AttributeType="S") for k in ("pk", "sk")],
        BillingMode="PAY_PER_REQUEST",
    )
    archive = Store(db, PreviewArchive())
    delivery = Store(db, OperationsLedger("early"))
    monkeypatch.setenv("PURPOSE", "early")
    monkeypatch.setenv("UNTIL", early.STOP.isoformat())
    monkeypatch.setenv("LIVE_ENABLED", "true")
    clock.at = early.START
    target = (delivery, clock)
    assert call(target, "admin/pilot/status")["until"] is None
    row = daily.get(PK, "PAIR")
    row.pop("revision")
    archive.commit(row)
    assert call(target, "admin/pilot/status")["until"] == STOP
    assert len(call(target, "admin/pilot/news")["items"]) == 2
    assert not delivery.get(PK, "PAIR")
    clock.at = early.STOP
    with pytest.raises(ApiError):
        call(target, "admin/pilot/news")
