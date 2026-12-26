"""Only the owner desk can suggest leaving a new draft undecided."""

from datetime import timedelta

import pytest
from test_early_operations import _eight_papers
from test_early_operations import isolated as isolated
from test_operations import call, wake
from test_operations import env as env
from test_replay_publication import mixed as mixed

from pjt03.common.clock import millis
from pjt03.daily import early
from pjt03.daily.approval import article_seal
from pjt03.daily.desk import minute


def suggestions(isolated):
    items = call(isolated, "admin/desk")["articles"]
    return [item for item in items if "reserve_suggestion" in item]


def approve(isolated, row):
    call(
        isolated,
        "admin/decision",
        dict(
            id=row["sk"], version=row["revision"], action="approve", confirmed=True, reason="確認"
        ),
    )


@pytest.fixture
def shortlist(isolated, monkeypatch):
    store, clock = isolated
    clock.at = minute(early.WEEK_FIRST - timedelta(days=1), 16)
    calls = _eight_papers(isolated, monkeypatch)
    assert wake(isolated) == "DONE"
    rows = list(store.query("NEWS", ""))
    assert len(rows) == 5
    assert not suggestions(isolated)
    approve(isolated, rows[0])
    return calls


def test_owner_hint_is_single_read_only_and_only_before_first_cutoff(isolated, shortlist):
    store, clock = isolated
    before = list(store.query("NEWS", ""))
    calls = shortlist.copy()
    (hint,) = suggestions(isolated)
    assert hint["reserve_suggestion"] is True
    assert hint["state"] == "READY" and not hint["carried"]
    assert hint["approval_day"] == str(early.WEEK_FIRST)
    assert suggestions(isolated) == [hint]
    assert list(store.query("NEWS", "")) == before
    assert not store.get("ISSUE", hint["approval_day"])
    clock.at = minute(early.WEEK_FIRST, 6, 45)
    assert suggestions(isolated)[0]["id"] == hint["id"]
    clock.advance(1)
    assert not suggestions(isolated)
    assert shortlist == calls


def test_invalid_approved_draft_does_not_cover_the_morning(isolated, shortlist):
    store, _ = isolated
    approved = next(row for row in store.query("NEWS", "") if row["state"] == "APPROVED")
    approved["seal"] = "invalid"
    store.commit(approved)
    assert not suggestions(isolated)
    approved = store.get("NEWS", approved["sk"])
    approved["deadline"] = millis(minute(early.WEEK_FIRST, 7))
    approved["seal"] = article_seal(approved)
    store.commit(approved)
    assert not suggestions(isolated)


def test_no_suggestion_for_ineligible_or_unverified_material(isolated, shortlist):
    store, _ = isolated
    expired, stale, altered, urgent = [
        row for row in store.query("NEWS", "") if row["state"] == "READY"
    ]
    expired["expired"] = True
    stale["published_at"] = stale["carry_until"] * 1000 - 168 * 3600_000 - 1
    altered["proof_binding"] = "invalid"
    urgent["deadline"] = urgent["carry_until"] * 1000
    store.commit(expired, stale, altered, urgent)
    assert not suggestions(isolated)


def test_live_permission_must_outlast_tomorrows_purge(isolated, shortlist):
    store, _ = isolated
    assert len(suggestions(isolated)) == 1
    binding = store.get("SETUP", "READY")
    binding["until"] = millis(minute(early.WEEK_FIRST + timedelta(days=1), 7, 15))
    store.commit(binding)
    items = call(isolated, "admin/desk")["articles"]
    assert len(items) == 5
    assert all("reserve_suggestion" not in item for item in items)


def test_shared_slots_can_cover_today_but_never_suggest_a_one_day_replay(isolated, mixed):
    desk, normal, replays = mixed
    store, _ = isolated
    approve(isolated, store.get("NEWS", replays[0]))
    (hint,) = suggestions(isolated)
    assert hint["id"] == normal and hint["slots"]["approved"] == 1
    approve(isolated, store.get("NEWS", normal))
    assert not suggestions(isolated)
    assert not desk.listing()[0]


def test_uncapped_mixed_edition_has_no_slot_banner_or_reserve_hint(isolated, mixed, monkeypatch):
    desk, normal, replays = mixed
    store, clock = isolated
    approve(isolated, store.get("NEWS", normal))
    assert any("slots" in row for row in desk.admin())
    # Run the manual publication policy against the same approved source grants.
    monkeypatch.setattr(desk.store, "publish_all_approved", True, raising=False)
    assert all("slots" not in row and "reserve_suggestion" not in row for row in desk.admin())
    for key in replays:
        approve(isolated, store.get("NEWS", key))
    clock.at = minute(clock.at.date() + timedelta(days=1), 7)
    issue = desk.publish()
    assert set(issue["ids"]) == {normal, *replays}
    assert not issue.get("replay_overflow") and not issue["carry"]
