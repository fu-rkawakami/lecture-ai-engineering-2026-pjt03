"""The one-edition fact replay competes for the same slots as the routine issue."""

from datetime import timedelta

import pytest
from test_early_harvest import ir
from test_early_operations import isolated as isolated
from test_fact_replay import invoke, setup
from test_operations import call, mock_services, wake
from test_operations import env as env

from pjt03.common.config import Hold
from pjt03.daily import early, followup, retention
from pjt03.daily.desk import minute
from pjt03.operations import fact_replay as replay


@pytest.fixture
def mixed(isolated, monkeypatch):
    store, clock = isolated
    clock.at = early.START.replace(day=22, hour=16)
    mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert wake(isolated) == "DONE"
    (normal,) = store.query("NEWS", "")
    desk, board, sources = setup(isolated)
    # Fresh enough for the next morning; age alone would not stop overflow.
    for source in sources:
        source["date"] = "2026-12-22"
    ids = replay.install(desk, board, sources)
    for eid in ids:
        assert invoke(isolated, eid)["state"] == "SELECTED"
        assert invoke(isolated, eid, "replay_reviewed_facts")["state"] == "READY"
    return desk, normal["sk"], ids


def test_replay_shared_limit_and_explicit_expiry(isolated, mixed):
    desk, normal, ids = mixed
    store, clock = isolated
    day = str(replay.DAY)
    dashboard = call(isolated, "admin/desk")
    articles = dashboard["articles"]
    assert len(articles) == 6
    assert {a["id"] for a in articles if a.get("fact_replay")} == set(ids)
    assert all(a["slots"] == dict(day=day, limit=5, approved=0) for a in articles)
    assert all(
        not a["returnable"] and a["approval_last"] == day for a in articles if a.get("fact_replay")
    )
    for article in articles:
        desk.decide(article["id"], article["version"], "approve", "", confirmed=True)
    approved = desk.admin()
    assert all(a["slots"]["approved"] == 6 for a in approved)
    ranked = sorted(approved, key=lambda a: a["slots"]["rank"])
    assert ranked[0]["id"] == normal
    overflow = ranked[-1]["id"]
    assert overflow in ids
    clock.at = minute(replay.DAY, 7)
    issue = desk.publish()
    assert issue["ids"] == [a["id"] for a in ranked[:5]]
    assert issue["carry"] == 0 and issue["replay_overflow"] == 1
    assert next(a for a in desk.admin() if a["id"] == overflow)["publication_closed"]
    assert "fact_replay" not in desk.detail(ranked[1]["id"])
    dashboard = call(isolated, "admin/desk")
    today = dashboard["insights"]["days"][-1]
    assert (today["drafts"], today["approved"], today["published"]) == (6, 6, 5)
    assert today["fact_replay"] == dict(drafts=5, approved=5, published=4)
    clock.at = minute(replay.DAY, 7, 15)
    retention.expire(store, clock.at)
    assert not store.get("NEWS", overflow)["evidence"]["facts"]
    clock.at += timedelta(days=1)
    assert desk._usable(store.get("NEWS", overflow))
    following = desk.publish()
    assert following["ids"] == [] and following["candidates"] == following["pending"] == 0
    assert len(desk.listing()[0]) == 5


def test_replay_unapproved_or_missed_never_rolls_over(isolated, mixed):
    desk, normal, ids = mixed
    store, clock = isolated
    for eid in (normal, ids[0]):
        desk.decide(eid, store.get("NEWS", eid)["revision"], "approve", "", confirmed=True)
    clock.at = minute(replay.DAY, 6, 45) + timedelta(seconds=1)
    with pytest.raises(Hold, match="WINDOW_CLOSED"):
        desk.decide(ids[1], store.get("NEWS", ids[1])["revision"], "approve", "", confirmed=True)
    clock.at = minute(replay.DAY, 7, 15)
    retention.expire(store, clock.at)
    assert all(store.get("NEWS", eid)["expired"] for eid in ids[1:])
    clock.at += timedelta(days=1)
    assert next(a for a in desk.admin() if a["id"] == ids[0])["publication_closed"]
    issue = desk.publish()
    assert issue["ids"] == [normal] and issue["candidates"] == 1


def test_replay_rejection_does_not_request_routine_generation(isolated, mixed, monkeypatch):
    desk, normal, ids = mixed
    store, clock = isolated
    for eid in ids[:2]:
        version = store.get("NEWS", eid)["revision"]
        with pytest.raises(Hold, match="INVALID_ACTION"):
            desk.decide(eid, version, "rewrite", "表現を見直してください", confirmed=True)
        desk.decide(eid, version, "reject", "掲載見送り")
    store.commit(
        dict(
            pk="CACHE",
            sk=f"SPARES#{replay.DAY}",
            grant=desk.permit.grant,
            entries=[dict(sk="unused")],
            expires_at=int(clock.at.timestamp()) + 300,
        )
    )
    monkeypatch.setattr(followup, "_generate", lambda *a, **kw: pytest.fail("unexpected refill"))
    assert followup.follow_up(desk, replay.DAY) is None
    chosen = [normal, *ids[2:4]]
    for eid in chosen:
        desk.decide(eid, store.get("NEWS", eid)["revision"], "approve", "", confirmed=True)
    clock.at = minute(replay.DAY, 7)
    issue = desk.publish()
    assert set(issue["ids"]) == set(chosen)
    assert issue["pending"] == 1 and issue["carry"] == 0
