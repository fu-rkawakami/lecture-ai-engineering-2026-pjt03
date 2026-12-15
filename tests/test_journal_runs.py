from datetime import UTC, timedelta
from unittest.mock import patch

import pytest
from moto import mock_aws

from pjt03.adapters.dynamo import Store
from pjt03.adapters.dynamo import test_client as fixture_client
from pjt03.common.clock import FixtureClock, slot_id
from pjt03.entrypoints.journal import NAME, STOP, Sandbox, run
from pjt03.entrypoints.journal_runs import FIRST_DAY, PK, execute, slots, summary


@pytest.fixture
def db():
    with mock_aws():
        c = fixture_client()
        c.create_table(
            TableName=NAME,
            KeySchema=[
                dict(AttributeName="pk", KeyType="HASH"),
                dict(AttributeName="sk", KeyType="RANGE"),
            ],
            AttributeDefinitions=[dict(AttributeName=k, AttributeType="S") for k in ("pk", "sk")],
            BillingMode="PAY_PER_REQUEST",
        )
        yield Store(c, Sandbox())


def wake(db, index, day=FIRST_DAY, delay=0.35):
    phase, at = list(slots(day))[index]
    event = dict(phase=phase, scheduled_at=at.astimezone(UTC).isoformat().replace("+00:00", "Z"))
    return execute(db.client, event, FixtureClock(at + timedelta(seconds=delay)))


def report(db, day=FIRST_DAY):
    return summary(db, list(slots(day))[-1][1] + timedelta(minutes=5))


def test_duplicate_and_recovery(db):
    assert wake(db, 1) == {"state": "READY"}
    assert wake(db, 1)["duplicate"]
    assert wake(db, 3)["state"] == "PUBLISHED"
    assert wake(db, 4)["state"] == "PUBLISHED"
    r = report(db)
    assert r["completed"] == r["due"] == 1
    assert r["days"][0]["status"] == "OK"
    assert r["days"][0]["slots"][0]["state"] == "MISSING"
    assert r["days"][0]["slots"][1]["delay_ms"] == 350
    assert len(list(db.query(PK, ""))) == 3
    assert "article" not in str(r) and "id" not in str(r)
    assert report(db, FIRST_DAY + timedelta(days=1))["completed"] == 1


def test_manual_is_not_scheduled(db):
    run(db.client, FIRST_DAY, "bootstrap")
    assert report(db)["completed"] == 0
    wake(db, 0)
    wake(db, 2)
    assert report(db)["days"][0]["status"] == "MIXED"


def test_missing_and_late(db):
    assert wake(db, 2)["state"] == "NOT_READY"
    assert report(db)["completed"] == 0
    at = list(slots(FIRST_DAY))[2][1]
    assert summary(db, at)["due"] == 0
    with pytest.raises(ValueError):
        wake(db, 0, delay=180)
    with pytest.raises(ValueError):
        execute(db.client, dict(phase="prepare", scheduled_at=at.isoformat()), FixtureClock(at))
    assert wake(db, 0, day=STOP.date()) == dict(state="DISABLED")


def test_failed_or_stuck_receipt_is_not_success(db):
    with patch("pjt03.entrypoints.journal_runs.run", side_effect=ValueError("private")):
        with pytest.raises(ValueError):
            wake(db, 0)
    at = list(slots(FIRST_DAY))[1][1]
    db.commit(dict(pk=PK, sk=f"{FIRST_DAY.isoformat()}#{slot_id(at)}", state="RUNNING"))
    results = report(db)["days"][0]["slots"]
    assert [r["state"] for r in results[:2]] == ["FAILED", "INCOMPLETE"]
    assert "private" not in str(list(db.query(PK, "")))
