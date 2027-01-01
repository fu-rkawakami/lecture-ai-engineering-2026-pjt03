"""The day shown to the owner must be the day the issue then carries the approval."""

from dataclasses import replace
from datetime import date, datetime, timedelta

import pytest
from manual_case import begin, current, inputs
from test_admin_openapi import _validator
from test_admin_openapi import contract as contract
from test_daily_reserve import mixed as mixed
from test_early_harvest import ir
from test_early_operations import isolated as isolated
from test_operations import call, mock_services, start, wake
from test_operations import env as env
from test_six_articles import approval, script

from pjt03.common.clock import JST, millis
from pjt03.common.config import Hold
from pjt03.daily.approval import bind_draft
from pjt03.daily.desk import Desk, minute
from pjt03.operations import shared_run

HOUR = 3600_000
SECOND = timedelta(seconds=1)


def shown(env):
    (item,) = call(env, "admin/desk")["articles"]
    return item["publication_day"]


def approve(env):
    (item,) = call(env, "admin/desk")["articles"]
    call(env, "admin/decision", approval(item))


def listed(env):
    return [item["date"] for item in call(env, "v1/news")["items"]]


@pytest.fixture
def daily(env, monkeypatch):
    """One paper waiting in the normal service, and its original issue day."""
    script(monkeypatch, mock_services(env, monkeypatch, legacy=False))
    start(env)
    assert wake(env) == "DONE"
    (row,) = env[0].query("NEWS", "")
    return env, date.fromisoformat(row["due"])


def edit(env, **changes):
    (row,) = env[0].query("NEWS", "")
    row.update(changes)
    bind_draft(row)  # The six-field draft is also bound to its next revision.
    env[0].commit(row)


@pytest.mark.parametrize("late", [False, True])
def test_daily_cutoff_predicts_the_actual_issue(daily, contract, late):
    env, due = daily
    store, clock = env
    day = due + timedelta(days=late)
    clock.at = minute(due, 6, 45) + late * SECOND
    (item,) = call(env, "admin/desk")["articles"]
    _validator(contract, {"$ref": "#/components/schemas/DeskArticle"}).validate(item)
    assert item["publication_day"] == str(day) and "approval_day" not in item
    approve(env)
    assert shown(env) == str(day)
    clock.at = minute(due, 7)
    wake(env)
    if late:
        assert not listed(env) and shown(env) == str(day)
        clock.at = minute(day, 7)
        wake(env)
    assert listed(env) == [str(day)]
    assert "publication_day" not in call(env, "admin/desk")["articles"][0]


def test_daily_review_end(daily):
    env, due = daily
    env[1].at = minute(due, 7, 15) - SECOND
    assert shown(env) == str(due + timedelta(days=1))
    env[1].at += SECOND
    assert shown(env) is None
    with pytest.raises(Hold, match="WINDOW_CLOSED"):
        approve(env)


def test_daily_missed_mornings(daily):
    env, due = daily
    store, clock = env
    edit(env, published_at=millis(minute(due + timedelta(days=2), 7)) - 72 * HOUR)
    approve(env)
    for at, day in (
        (minute(due, 7), due),  # The worker can still retry until 7:15.
        (minute(due, 7, 15), due + timedelta(days=1)),
        (minute(due + timedelta(days=2), 6), due + timedelta(days=2)),
        (minute(due + timedelta(days=2), 7, 15), None),
    ):
        clock.at = at
        assert shown(env) == (str(day) if day else None)
    clock.at = minute(due + timedelta(days=3), 7)
    wake(env)
    assert not listed(env)
    (item,) = call(env, "admin/desk")["articles"]
    assert item["state"] == "APPROVED" and item["publication_day"] is None


@pytest.mark.parametrize("age, late", [(168, False), (48, True)])
def test_freshness_edges_match_before_and_after_approval(daily, age, late):
    env, due = daily
    oldest = millis(minute(due, 7)) - age * HOUR
    env[1].at = minute(due, 6, 46 if late else 45)
    day = str(due + timedelta(days=late))
    edit(env, published_at=oldest - 1)
    assert shown(env) is None
    edit(env, published_at=oldest)
    assert shown(env) == day
    at = millis(minute(date.fromisoformat(day), 7))
    edit(env, deadline=at)
    assert shown(env) is None
    edit(env, deadline=at + 1)
    assert shown(env) == day
    approve(env)
    assert shown(env) == day


def test_stale_approval_is_still_accepted_but_has_no_day(daily):
    env, due = daily
    edit(env, published_at=millis(minute(due, 7)) - 168 * HOUR - 1)
    assert shown(env) is None
    approve(env)  # The candidate day never becomes a new condition of approval.
    (item,) = call(env, "admin/desk")["articles"]
    assert item["state"] == "APPROVED" and item["publication_day"] is None


def test_damaged_records_do_not_break_the_list(daily):
    env, due = daily
    (row,) = env[0].query("NEWS", "")
    proof = row["proof_binding"]
    edit(env, proof_binding="0" * 64)
    assert shown(env) is None
    edit(env, proof_binding=proof)
    assert shown(env) == str(due)
    approve(env)
    (row,) = env[0].query("NEWS", "")
    edit(env, seal="0" * 64)
    assert shown(env) is None
    evidence = {k: v for k, v in row["evidence"].items() if k != "reference"}
    edit(env, evidence=evidence)
    assert shown(env) is None


def test_rejected_draft_omits_the_day(daily):
    env, _ = daily
    (item,) = call(env, "admin/desk")["articles"]
    call(
        env,
        "admin/decision",
        dict(
            id=item["id"],
            version=item["version"],
            action="reject",
            confirmed=False,
            reason="見送り",
        ),
    )
    (item,) = call(env, "admin/desk")["articles"]
    assert item["state"] == "REJECTED" and "publication_day" not in item


def test_permission_is_checked_for_that_morning(isolated, mixed):
    desk, normal, replays = mixed
    store, clock = isolated
    day = date(2026, 12, 23)
    release = millis(minute(day, 7))

    def days(desk):
        return {item["id"]: item["publication_day"] for item in desk.admin()}

    everything = dict.fromkeys([normal, *replays], str(day))
    assert days(desk) == everything
    # A grant that ends at seven covers the review, but not the issue.
    for until, expected in ((release, None), (release + 1, str(day))):
        ending = Desk(store, clock, replace(desk.permit, until=until))
        assert set(days(ending).values()) == {expected}
    for key in replays[:1] + [normal]:
        row = store.get("NEWS", key)
        desk.decide(
            key,
            row["revision"],
            "approve",
            "",
            confirmed=True,
            confirmed_article_format="legacy",
        )
    assert days(desk) == everything
    # Official sources also need their own registration through that morning.
    binding = store.get("SETUP", "READY")
    store.commit(binding | dict(until=release))
    assert days(desk) == dict.fromkeys(replays) | {normal: str(day)}


def test_slots_do_not_change_the_day(isolated, mixed):
    desk, normal, replays = mixed
    _, clock = isolated
    day = "2026-12-23"
    for item in desk.admin():
        desk.decide(
            item["id"],
            item["version"],
            "approve",
            "",
            confirmed=True,
            confirmed_article_format="legacy",
        )
    items = desk.admin()
    assert {item["publication_day"] for item in items} == {day}
    assert max(item["slots"]["rank"] for item in items) > items[0]["slots"]["limit"]
    clock.at = minute(date(2026, 12, 23), 7)
    assert len(desk.publish()["ids"]) == 5
    (left,) = [item for item in desk.admin() if item["state"] == "APPROVED"]
    assert left["publication_day"] is None  # A fact replay never moves to another issue.


def test_issue_is_final_before_the_window_ends(isolated, mixed):
    desk, normal, replays = mixed
    _, clock = isolated
    row = desk.store.get("NEWS", replays[0])
    desk.decide(
        row["sk"], row["revision"], "approve", "", confirmed=True, confirmed_article_format="legacy"
    )

    def days():
        return {item["id"]: item.get("publication_day") for item in desk.admin()}

    clock.at = minute(date(2026, 12, 23), 7)
    waiting = dict.fromkeys(replays) | {normal: "2026-12-24"}
    assert days() == waiting | {replays[0]: "2026-12-23"}
    desk.publish()
    assert days() == waiting


def test_one_instant_for_the_whole_list(isolated, mixed, monkeypatch):
    desk, _, replays = mixed
    _, clock = isolated
    clock.at = minute(date(2026, 12, 23), 6, 35)
    now = Desk.now

    def tick(self):
        clock.advance(60)
        return now(self)

    monkeypatch.setattr(Desk, "now", tick)
    items = {item["id"]: item for item in desk.admin()}
    assert clock.at > minute(date(2026, 12, 23), 6, 45)
    assert {items[key]["publication_day"] for key in replays} == {"2026-12-23"}
    assert not any(item["approval_closed"] for item in items.values())


@pytest.fixture
def manual(isolated, monkeypatch):
    _, clock = isolated
    clock.at = datetime(2027, 2, 10, 15, tzinfo=JST)
    run = begin(isolated, monkeypatch)
    shared_run.move(run, minute(run.day, 18, 3))
    run = current(isolated)
    store, sim, _ = shared_run.session(run)
    calls = mock_services((store, sim), monkeypatch, lambda at, **kw: ir(at=at, **kw), legacy=False)
    script(monkeypatch, calls)
    shared_run.execute(run, inputs=inputs(run))
    return isolated, run.day + timedelta(days=1)


def advance(env, days):
    run = current(env)
    shared_run.advance(run, run.day + timedelta(days=days))


@pytest.mark.parametrize("moved, late", [(0, 0), (1, 1), (2, None)])
def test_manual_waiting_draft(manual, moved, late):
    env, due = manual
    if moved:
        advance(env, moved)
    (item,) = call(env, "admin/desk")["articles"]
    if late is None:
        assert item["approval_closed"] and item["publication_day"] is None
        return
    day = str(due + timedelta(days=late))
    assert item["publication_day"] == item["approval_day"] == day
    approve(env)
    assert shown(env) == day and not listed(env)
    advance(env, 1)
    assert listed(env) == [day]


@pytest.mark.parametrize("moved", [1, 2, 3])
def test_manual_approved_draft(manual, moved):
    env, due = manual
    approve(env)
    assert shown(env) == str(due)
    advance(env, moved)
    if moved == 3:
        (item,) = call(env, "admin/desk")["articles"]
        assert item["state"] == "APPROVED" and item["publication_day"] is None
        assert not listed(env)
    else:
        assert listed(env) == [str(due + timedelta(days=moved - 1))]


def test_contract(contract):
    article = _validator(contract, {"$ref": "#/components/schemas/DeskArticle"})
    old = dict(discovery_source_ids=None, evidence_sources=None)
    for value in (None, "2027-02-08"):
        article.validate(old | dict(publication_day=value))
    for bad in ("", "tomorrow", "2027-02-30", 20270208, False):
        assert not article.is_valid(old | dict(publication_day=bad))
