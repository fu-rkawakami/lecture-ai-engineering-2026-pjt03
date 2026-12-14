"""Local-ledger-only retention with synthetic rows and no network."""

from datetime import datetime

import pytest
from moto import mock_aws

from pjt03.adapters.dynamo import Store, create_fixture_table
from pjt03.adapters.dynamo import test_client as fixture_client
from pjt03.common.clock import JST, millis
from pjt03.common.config import LOCAL_ENDPOINT, DailyLedger, Settings
from pjt03.daily.inbox import PK
from pjt03.daily.retention import expire
from pjt03.editorial.selection import Hold

NOW = datetime(2027, 2, 8, 7, 15, tzinfo=JST)
AT = millis(NOW) // 1000


@pytest.fixture
def store(monkeypatch):
    monkeypatch.setattr(DailyLedger, "fetch_enabled", False)
    with mock_aws():
        client = fixture_client()

        def make(purpose):
            ledger = Store(client, DailyLedger(purpose))
            create_fixture_table(client, ledger.table)
            return ledger

        yield make


@pytest.mark.parametrize("purpose", ["daily", "candidate"])
def test_expire_then_revoke_is_idempotent(store, purpose):
    db = store(purpose)
    db.commit(
        dict(pk=PK, sk="ITEM#expired", expires_at=AT, items=["fictional"]),
        dict(pk=PK, sk="ITEM#future", expires_at=AT + 1),
        dict(pk=PK, sk="ITEM#metadata"),
        dict(pk="CACHE", sk="cached", expires_at=AT - 1),
        dict(pk="CACHE", sk="future", expires_at=AT + 5),
        dict(pk="NEWS", sk="id", expires_at=AT - 1, evidence=dict(facts=["fictional"])),
        dict(pk="REVIEW", sk="id", expires_at=AT - 1),
        dict(pk="DECISION#id", sk="V#1", action="approve", reason="fictional note"),
        dict(pk="DECISION#orphan", sk="V#2", action="hide", reason="orphaned note"),
        dict(pk="DECISION#id", sk="V#3", action="hide"),
        dict(pk="COST", sk="day", spent=42, expires_at=AT - 1),
        dict(pk=PK, sk="STATE", blocked=True, expires_at=AT - 1),
        dict(pk=PK, sk="RUN#day", status="DONE", expires_at=AT - 1),
    )
    assert expire(db, NOW) == 2
    assert expire(db, NOW) == 0
    assert db.get(PK, "ITEM#future") and db.get(PK, "ITEM#metadata")
    assert not db.get("CACHE", "cached") and db.get("CACHE", "future")
    assert db.get("NEWS", "id") and db.get("REVIEW", "id")
    assert db.get("DECISION#id", "V#1")["reason"] == "fictional note"
    assert expire(db, NOW, revoke=True) == 7
    assert expire(db, NOW, revoke=True) == 0
    for pk, prefix in [(PK, "ITEM#"), ("CACHE", ""), ("NEWS", ""), ("REVIEW", "")]:
        assert not list(db.query(pk, prefix))
    for pk, sk in [("DECISION#id", "V#1"), ("DECISION#orphan", "V#2")]:
        row = db.get(pk, sk)
        assert row["revision"] == 2 and "reason" not in row and row["action"]
    assert db.get("DECISION#id", "V#3")["revision"] == 1
    assert db.get("COST", "day")["spent"] == 42
    assert db.get(PK, "STATE")["blocked"] and db.get(PK, "RUN#day")["status"] == "DONE"


def test_deny_unrelated_or_redirected_store(store):
    db = store("daily")
    other = Store(db.client, Settings("local", "candidate", LOCAL_ENDPOINT))
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        expire(other, NOW, revoke=True)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        expire(db, NOW, revoke="false")
    db.table = other.table
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        expire(db, NOW, revoke=True)


@pytest.mark.parametrize("redact", [True, False])
def test_concurrent_revision_not_lost(store, monkeypatch, redact):
    db = store("daily")
    row = dict(pk="DECISION#id" if redact else "CACHE", sk="x", reason="old", expires_at=AT)
    db.commit(row)
    method = "update_item" if redact else "delete_item"
    original = getattr(db.client, method)

    def race(**kwargs):
        row.update(reason="new", expires_at=AT + 3600)
        db.commit(row)
        return original(**kwargs)

    monkeypatch.setattr(db.client, method, race)
    with pytest.raises(Hold, match="STORE_CONFLICT"):
        expire(db, NOW, revoke=redact)
    assert db.get(row["pk"], row["sk"])["reason"] == "new"
