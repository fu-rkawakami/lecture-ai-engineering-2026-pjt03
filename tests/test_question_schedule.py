"""A separately approved quiz attaches at the next issue without republishing its story."""

from dataclasses import replace
from datetime import timedelta

import pytest
from test_daily_desk import DAY, MORNING, night, queue
from test_daily_desk import desk as desk
from test_daily_reader import _api
from test_early_discovery import request_draft, services
from test_early_harvest import ir
from test_early_operations import isolated as isolated
from test_operations import call, mock_services, wake
from test_operations import env as env

from pjt03.adapters.dynamo import Conflict
from pjt03.common.clock import millis
from pjt03.daily import early, harvest
from pjt03.daily.approval import with_supplement
from pjt03.daily.desk import Desk
from pjt03.daily.retention import redact_evidence
from pjt03.editorial.selection import Hold
from pjt03.operations import runtime
from pjt03.operations.insights import _summary

NEXT = MORNING + timedelta(days=1)


def article(desk):
    night(desk)
    queue(desk, "a")
    desk.decide("a", 1, "approve", "記事だけ", confirmed=True, confirmed_article_format="legacy")
    desk.clock.at = MORNING
    desk.publish()
    return desk.store.get("NEWS", "a")


def schedule(desk):
    original = article(desk)
    desk.decide("a", original["revision"], "approve_question", "設問と出典を確認")
    return original


def test_same_edition_on_retry_with_no_new_items(desk):
    api = _api(desk)
    before = article(desk)
    initial = api.detail("a")
    original_issue = desk.store.get("ISSUE", DAY.isoformat())
    assert desk.admin()[0]["can_schedule_question"]
    version = before["revision"]
    desk.clock.advance(899)
    desk.decide("a", version, "approve_question", "")
    view = desk.admin()[0]
    assert not view.get("can_schedule_question") and not view["with_question"]
    assert view["question_scheduled_for"] == NEXT.date().isoformat()
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        desk.decide("a", version, "approve_question", "")
    with pytest.raises(Hold):
        desk.decide("a", view["version"], "approve_question", "")
    pending = desk.store.get("NEWS", "a")
    assert _summary([pending])["approved_questions"] == 1
    assert desk.publish() == original_issue
    desk.clock.advance(1)
    redact_evidence(pending)
    desk.store.commit(pending)
    assert api.detail("a") == initial
    night(desk, NEXT.date())
    desk.clock.at = NEXT
    assert not desk.detail("a")["question"]
    issued = desk.publish()
    assert not issued["ids"] and not issued["seals"] and not issued["candidates"]
    saved = desk.store.get("NEWS", "a")
    assert desk.publish() == issued
    assert desk.store.get("NEWS", "a") == saved
    assert desk.store.get("ISSUE", DAY.isoformat()) == original_issue
    for key in ("item", "listed", "seal", "approved_at", "published_revision", "rank"):
        assert before[key] == saved[key]
    assert not saved["evidence"]["facts"]
    assert api.news()["total"] == 1 and not api.news()["today_count"]
    assert api.detail("a")["question"] and "正答の根拠" not in str(api.detail("a"))
    assert api.detail("a")["article"]["entry_version"] != initial["article"]["entry_version"]
    assert desk.admin()[0]["with_question"] and "question_scheduled_for" not in desk.admin()[0]
    choice, reason = before["item"]["question"]["answer"]
    with pytest.raises(Hold):
        desk.answer("a", version, choice, reason)
    assert desk.answer("a", saved["revision"], choice, reason)[1].grade.correct


@pytest.mark.parametrize(
    "failure", ["expired", "no_evidence", "changed", "short_grant", "supplement"]
)
def test_no_new_approval_outside_original_review(desk, failure):
    row = article(desk)
    if failure == "expired":
        desk.clock.advance(900)
    elif failure == "short_grant":
        desk.permit = replace(desk.permit, until=millis(NEXT))
    elif failure == "supplement":
        row = with_supplement(
            row,
            dict(detail="詳しい内容", significance="使い方と注意点", example="仮の活用例"),
            millis(desk.now()),
            owner="owner",
        )
        desk.store.commit(row)
    else:
        if failure == "changed":
            row["item"]["question"]["rationale"] += "修正"
        else:
            redact_evidence(row)
        desk.store.commit(row)
    assert not desk.admin()[0].get("can_schedule_question")
    with pytest.raises(Hold):
        desk.decide("a", row["revision"], "approve_question", "")


def test_withdrawal_wins_race_with_morning_cas(desk, monkeypatch):
    schedule(desk)
    desk.clock.at = NEXT
    commit = desk._commit

    def race(issue, *rows, **options):
        other = Desk(desk.store, desk.clock, desk.permit)
        other.decide("a", other.admin()[0]["version"], "hide", "取り下げ")
        commit(issue, *rows, **options)

    with monkeypatch.context() as patch:
        patch.setattr(desk, "_commit", race)
        with pytest.raises(Conflict):
            desk.publish()
    assert not desk.store.get("ISSUE", NEXT.date().isoformat())
    assert not desk.publish()["ids"]
    assert not desk.listing()[0]
    with pytest.raises(Hold):
        desk.detail("a")


@pytest.mark.parametrize("already_active", [True, False])
def test_tampered_approval_cannot_attach(desk, already_active):
    schedule(desk)
    desk.clock.at = NEXT
    if already_active:
        desk.publish()
    copy = desk.store.get("NEWS", "a")
    copy["question_approval"]["approved_at"] += 1
    desk.store.commit(copy)
    assert not desk.publish()["ids"]
    assert not desk.detail("a")["question"]
    assert not desk.admin()[0].get("question_scheduled_for")


@pytest.mark.parametrize("delay", [timedelta(minutes=15), timedelta(days=1)])
def test_missed_update_does_not_roll_over(desk, delay):
    schedule(desk)
    desk.clock.at = NEXT + delay
    assert not desk.publish()["ids"]
    assert not desk.detail("a")["question"]
    assert "question_scheduled_for" not in desk.admin()[0]
    assert desk.admin()[0]["question_missed_on"] == NEXT.date().isoformat()


def test_final_day_rejects_new_schedule_even_with_evidence(isolated, monkeypatch):
    store, clock = isolated
    clock.at = early.START.replace(day=26, hour=16)
    mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    # A synthetic Saturday edition exercises the last possible approval date.
    monkeypatch.setattr(harvest, "missing_issue", lambda *a, **kw: False)
    assert wake(isolated) == "DONE"
    current = Desk(store, clock, runtime.active(store, clock.at))
    (draft,) = current.admin()
    current.decide(
        draft["id"],
        draft["version"],
        "approve",
        "記事だけ",
        confirmed=True,
        confirmed_article_format="legacy",
    )
    clock.at = early.LAST.replace(hour=7)
    assert wake(isolated) == "PUBLISHED"
    (row,) = current.admin()
    assert row["facts"] and row["question"] and not row.get("can_schedule_question")
    with pytest.raises(Hold, match="WINDOW_CLOSED"):
        current.decide(row["id"], row["version"], "approve_question", "")


@pytest.mark.parametrize("withdraw", [False, True])
def test_product_release_and_paper_against_live_permissions(isolated, monkeypatch, withdraw):
    store, clock = isolated
    calls, get, search = services(isolated, monkeypatch)
    assert wake(isolated) == "WAITING"
    request_draft(isolated, call(isolated, "admin/discovery"))
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    expected = list(calls), get.call_count, search.call_count

    def approve(action):
        rows = call(isolated, "admin/desk")["articles"]
        assert len(rows) == 2
        for draft in rows:
            if action == "approve_question":
                assert draft["can_schedule_question"]
            call(
                isolated,
                "admin/decision",
                dict(
                    id=draft["id"],
                    version=draft["version"],
                    action=action,
                    confirmed=True,
                    **(
                        {"confirmed_article_format": "legacy"}
                        if action in ("approve", "approve_both")
                        else {}
                    ),
                    reason="確認",
                ),
            )

    approve("approve")
    clock.at = early.START.replace(day=17, hour=7)
    assert wake(isolated) == "PUBLISHED"
    approve("approve_question")
    clock.advance(900)
    assert wake(isolated) == "OK"
    rows = call(isolated, "admin/desk")["articles"]
    assert all(not r["facts"] and r["question_scheduled_for"] == "2026-12-18" for r in rows)
    product = next(r for r in rows if r.get("release_granted"))
    if withdraw:
        call(isolated, "admin/release/revoke", dict(id=product["id"], version=product["version"]))
    clock.at = early.START.replace(day=18, hour=7)
    current = Desk(store, clock, runtime.active(store, clock.at))
    assert wake(isolated) == "NO_PUBLICATION"
    issue = store.get("ISSUE", clock.at.date().isoformat())
    assert store.get("WEB_CHECK", issue["sk"])["state"] == "OK"
    assert not issue["ids"]
    from pjt03.operations import probe

    original = probe.get
    seen = set()

    def stale(**query):
        detail = original(**query)
        if entry := query.get("entry"):
            seen.add(entry)
            detail.pop("question", None)
        return detail

    assert probe.verify_remote(current, issue) == ""
    with monkeypatch.context() as patch:
        patch.setattr(probe, "get", stale)
        assert probe.verify_remote(current, issue) == "DETAIL_MISMATCH"
        assert seen and seen.issubset(issue["question_updates"])
    items, _ = current.listing()
    assert len(items) == 2 - int(withdraw) and all(r["question"] for r in items)
    assert (calls, get.call_count, search.call_count) == expected
