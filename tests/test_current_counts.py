"""The counts of a pinned ledger follow the approvals that still hold. Synthetic articles only."""

import sys
from copy import deepcopy

import pytest
from manual_case import current, pin
from test_admin_openapi import contract as contract
from test_approval_target import (
    NEXT_DAY,
    A,
    B,
    allow_carry,
    decide,
    desk,
    move,
    news,
    prepare,
    publish,
    rename_run,
    save,
)
from test_approval_target import ready as ready
from test_early_operations import isolated as isolated
from test_manual_visibility import DUE_DAY, _build_release_article
from test_operations import dispatch
from test_operations import env as env

from pjt03.common.config import digest, encoded
from pjt03.daily.approval import proof_binding
from pjt03.daily.desk import Desk
from pjt03.operations import console, shared_run

FIELDS = ("drafts", "approved", "approved_questions", "pending", "reviewed")


def board(isolated, day=DUE_DAY):
    """One answer: its counts for that day, and the states in its list."""
    view = dispatch(isolated, "admin/desk")
    (row,) = [d for d in view["insights"]["days"] if d["day"] == str(day)]
    return [row[k] for k in FIELDS], {i["id"]: i["state"] for i in view["articles"]}


def counts(isolated):
    return board(isolated)[0]


def withdraw_source(isolated, key=A):
    store = desk(isolated).store
    setup = store.get("SETUP", "READY")
    approval = store.get("NEWS", key)["release"]["rights"]["approval"]
    setup["primary_approvals"].remove(approval)
    store.commit(setup)


def more(isolated, *cases):
    """Further articles of the same grant, saved as they would be after that time."""
    store = desk(isolated).store
    setup = store.get("SETUP", "READY")
    for i, (state, extra) in enumerate(cases):
        row = _build_release_article(
            f"{i:x}" * 64, grant=setup["grant"], plan=setup["discovery_plan"], state=state
        )
        rights = row["release"]["rights"]
        if extra.pop("replay", False):
            rights["replay_id"] = f"replay-{i}"
        row.update(with_question=True, **extra)
        row["proof_binding"] = proof_binding(row)
        setup["primary_approvals"].append(rights["approval"])
        setup["release_grants"][rights["approval"]] = digest(encoded(rights))
        store.commit(row)
    store.commit(setup)


def test_an_approval_waiting_to_be_given_again(isolated, ready, contract):
    decide(isolated, "approve_both")
    assert counts(isolated) == [2, 1, 1, 1, 1]
    rename_run(isolated)
    assert counts(isolated) == [2, 0, 0, 2, 1]
    contract.validate(dispatch(isolated, "admin/desk"))
    given = [i for i in dispatch(isolated, "admin/desk")["articles"] if i["id"] == A]
    body = dict(id=A, version=given[0]["version"], action="approve", reason="架空", confirmed=True)
    body.update(
        confirmed_article_format="legacy",
        reapproval_confirmation=given[0]["reapproval"]["confirmation"],
        review=dict(seconds=30, human="unknown"),
    )
    dispatch(isolated, "admin/decision", body)
    # Neither another article nor another first review, but the time that it took.
    assert counts(isolated) == [2, 1, 0, 1, 1]
    quality = dispatch(isolated, "admin/desk")["insights"]["quality"]
    assert (quality["measured"], quality["seconds"]) == (1, 30)
    assert not any(quality[k] for k in ("tp", "fp", "fn", "tn", "edits"))
    publish(isolated)
    assert counts(isolated) == [2, 1, 0, 0, 1]


def test_an_approval_that_lost_its_permission(isolated, ready):
    """The list no longer has the article. Only what happened in the past stays counted."""
    decide(isolated, "approve_both")
    withdraw_source(isolated)
    assert board(isolated) == ([2, 0, 0, 1, 1], {B: "READY"})


def test_an_approval_that_cannot_be_given_again(isolated, ready):
    decide(isolated, "approve_both")
    allow_carry(isolated, B)
    rename_run(isolated)
    move(isolated, 6, 46)
    row, states = board(isolated)
    assert row == [2, 0, 0, 1, 1] and states == {A: "APPROVED", B: "READY"}
    decide(isolated, "hide")
    assert counts(isolated) == [2, 0, 0, 1, 1]


@pytest.mark.parametrize("pinned", [False, True])
def test_the_list_and_the_counts_come_from_one_reading(isolated, monkeypatch, pinned):
    """A decision in between is in both or in neither. Older ledgers keep their two readings."""
    prepare(isolated, monkeypatch, pinned=pinned)
    admin, client, read, deciding = Desk.admin, isolated[0].client, [], False
    query = client.query

    def then_approve(self, *args):
        nonlocal deciding
        result = admin(self, *args)
        monkeypatch.setattr(Desk, "admin", admin)
        deciding = True
        try:
            decide(isolated, "approve_both")
        finally:
            deciding = False
        return result

    def count(**kwargs):
        if not deciding and kwargs["ExpressionAttributeValues"][":pk"]["S"].endswith("#NEWS"):
            assert kwargs["ConsistentRead"] is True
            read.append(1)
        return query(**kwargs)

    monkeypatch.setattr(Desk, "admin", then_approve)
    monkeypatch.setattr(client, "query", count)
    row, states = board(isolated)
    assert states == {A: "READY", B: "READY"}
    assert row == ([2, 0, 0, 2, 0] if pinned else [2, 1, 1, 1, 1])
    assert len(read) == (2 if pinned else 3)  # One is for the readers' own list.
    read.clear()
    assert counts(isolated) == [2, 1, 1, 1, 1]
    assert len(read) == (2 if pinned else 3)


@pytest.mark.parametrize("pinned", [False, True])
def test_archived_and_published_articles_stay_in_the_totals(isolated, monkeypatch, pinned):
    prepare(isolated, monkeypatch, pinned=False)
    decide(isolated, "approve_both")
    publish(isolated)
    log = [dict(version=1, action="reject", at=1, seconds=None, human="unknown", judge="pass")]
    log[0].update(fields=[], round=0)
    more(
        isolated,
        ("PUBLISHED", dict(archived_at=1)),
        ("READY", dict(archived_at=1)),
        ("APPROVED", dict(archived_at=1)),
        ("REJECTED", dict(archived_at=1, operator_log=log)),
    )
    if pinned:
        pin(isolated, monkeypatch, current(isolated))
    row, states = board(isolated)
    assert states == {A: "PUBLISHED", B: "READY"}
    # Only the archived approval without an issue leaves the current ones.
    approved = 2 if pinned else 3
    assert row == [6, approved, approved, 0, 4]
    assert "0" * 64 not in str(dispatch(isolated, "admin/desk"))
    assert desk(isolated).store.get("ISSUE", str(DUE_DAY))["ids"] == [A]


def test_a_published_article_stays_after_its_run_and_its_permission(isolated, ready):
    decide(isolated, "approve_both")
    publish(isolated)
    rename_run(isolated)
    assert counts(isolated) == [2, 1, 1, 0, 1]
    withdraw_source(isolated)
    (day,) = [
        d for d in dispatch(isolated, "admin/desk")["insights"]["days"] if d["day"] == str(DUE_DAY)
    ]
    assert [day[k] for k in FIELDS] == [2, 1, 1, 0, 1]
    assert (day["published"], day["approved_at_cutoff"]) == (1, 1)


def test_a_question_added_to_a_published_article(isolated, ready):
    """Until its issue it follows its own approval. Afterwards it stays counted."""
    decide(isolated)
    publish(isolated)
    decide(isolated, "approve_question")
    assert counts(isolated) == [2, 1, 1, 0, 1]
    rename_run(isolated)
    assert counts(isolated) == [2, 1, 0, 0, 1]


def test_an_active_question_stays_with_its_article(isolated, ready):
    decide(isolated)
    publish(isolated)
    decide(isolated, "approve_question")
    move(isolated, 7, 0, NEXT_DAY)
    assert desk(isolated).publish()["question_updates"] == [A]
    rename_run(isolated)
    assert counts(isolated)[1:3] == [1, 1]


def test_the_rank_never_removes_an_approval(isolated, ready, monkeypatch):
    for key in (A, B):
        decide(isolated, key=key)
    monkeypatch.setattr(Desk, "publication_limit", lambda self, day: 1)
    monkeypatch.setattr(shared_run.Scoped, "publish_all_approved", False, raising=False)
    assert counts(isolated) == [2, 2, 0, 0, 2]


@pytest.mark.parametrize("pinned", [False, True])
def test_the_supplementary_articles_follow_the_same_rule(isolated, monkeypatch, pinned):
    prepare(isolated, monkeypatch, pinned=False)
    more(
        isolated,
        ("READY", dict(replay=True)),
        ("READY", dict(replay=True)),
        ("PUBLISHED", dict(replay=True, archived_at=1)),
    )
    for key in ("0" * 64, "1" * 64):
        decide(isolated, "approve_both", key)
    if pinned:
        pin(isolated, monkeypatch, current(isolated))

    def supplementary():
        view = dispatch(isolated, "admin/desk")
        (row,) = [d for d in view["insights"]["days"] if d["day"] == str(DUE_DAY)]
        assert row["fact_replay"] == dict(drafts=3, approved=row["approved"], published=None)
        return [row[k] for k in FIELDS]

    # The day's other two drafts wait for their first approval.
    assert supplementary() == ([5, 1, 1, 4, 3] if pinned else [5, 3, 3, 2, 3])
    withdraw_source(isolated, "0" * 64)
    assert supplementary() == ([5, 1, 1, 3, 3] if pinned else [5, 3, 3, 2, 3])


def test_a_damaged_record_leaves_the_other_counts(isolated, ready):
    for key in (A, B):
        decide(isolated, "approve_both", key)
    row = news(isolated)
    row["approval"] = "x"
    save(desk(isolated).store, row)
    assert counts(isolated) == [2, 1, 1, 0, 2]


def late_publication(monkeypatch, isolated, *actions):
    """Run one action after each of the next readings of the articles."""
    found, waiting, readings = Desk.found, list(actions), []

    def then_act(self):
        rows = found(self)
        if sys._getframe(1).f_code.co_name == "dashboard":
            readings.append(1)
            if waiting:
                waiting.pop(0)()
        return rows

    monkeypatch.setattr(Desk, "found", then_act)
    return readings


def whole(isolated, day=DUE_DAY):
    """Everything that one answer says about that day and its articles."""
    view = dispatch(isolated, "admin/desk")
    (row,) = [d for d in view["insights"]["days"] if d["day"] == str(day)]
    fields = (*FIELDS, "published", "visible")
    supplement = row.get("fact_replay")
    listed = {i["id"]: (i["state"], i.get("publication_day")) for i in view["articles"]}
    return [row[k] for k in fields], supplement, listed, view["metrics"]["published"]


@pytest.mark.parametrize("supplementary", [False, True])
def test_an_issue_saved_after_the_articles_were_read(isolated, ready, monkeypatch, supplementary):
    """The issue is read later than the articles, so without care it alone would be new."""
    key = A
    if supplementary:
        more(isolated, ("READY", dict(replay=True)))
        key = "0" * 64
    decide(isolated, "approve_both", key)
    move(isolated, 7, 5)
    readings = late_publication(monkeypatch, isolated, lambda: desk(isolated).publish())
    first = whole(isolated)
    assert first[2][key] == ("PUBLISHED", None) and len(readings) == 2
    assert first[0] == [2 + supplementary, 1, 1, 0, 1, 1, 1] and first[3] == 1
    if supplementary:
        assert first[1] == dict(drafts=1, approved=1, published=1)
    assert whole(isolated) == first and len(readings) == 3


@pytest.mark.parametrize("before_listing", [False, True])
def test_an_article_published_and_withdrawn_meanwhile(isolated, ready, monkeypatch, before_listing):
    """The readers' list alone can also be new. A withdrawal is never undone."""
    decide(isolated, "approve_both")
    move(isolated, 7, 5)
    if before_listing:
        readings, count = late_publication(monkeypatch, isolated), console.insights

        def then_publish(*args, **kwargs):
            result = count(*args, **kwargs)
            monkeypatch.setattr(console, "insights", count)
            desk(isolated).publish()
            return result

        monkeypatch.setattr(console, "insights", then_publish)
        assert whole(isolated)[0] == [2, 1, 1, 0, 1, 1, 1] and len(readings) == 2
        return

    def publish_and_hide():
        desk(isolated).publish()
        decide(isolated, "hide")

    readings = late_publication(monkeypatch, isolated, publish_and_hide)
    row, _, listed, visible = whole(isolated)
    assert row == [2, 0, 0, 0, 1, 1, 0] and len(readings) == 2
    assert listed[A] == ("HIDDEN", None) and visible == 0


def test_an_article_withdrawn_long_ago_is_read_once(isolated, ready, monkeypatch):
    for key in (A, B):
        decide(isolated, "approve_both", key)
    publish(isolated)
    decide(isolated, "hide")
    readings = late_publication(monkeypatch, isolated)
    row, _, listed, visible = whole(isolated)
    assert row == [2, 1, 1, 0, 2, 2, 1] and len(readings) == 1
    assert (listed[A][0], listed[B][0], visible) == ("HIDDEN", "PUBLISHED", 1)


def test_a_permission_that_ended_meanwhile_stays_ended(isolated, ready, monkeypatch):
    from pjt03.daily.read_model import article_stop_row, real_now_ms

    decide(isolated, "approve_both")
    move(isolated, 7, 5)

    def publish_and_withdraw():
        desk(isolated).publish()
        withdraw_source(isolated)
        d = desk(isolated)
        d.store.commit(article_stop_row(d.store, A, real_now_ms(d.store, d.now())))

    readings = late_publication(monkeypatch, isolated, publish_and_withdraw)
    row, _, listed, visible = whole(isolated)
    assert row == [2, 1, 1, 0, 1, 1, 0] and len(readings) == 2
    assert A not in listed and visible == 0


def test_a_question_published_meanwhile(isolated, ready, monkeypatch):
    decide(isolated)
    publish(isolated)
    decide(isolated, "approve_question")
    move(isolated, 7, 5, NEXT_DAY)
    readings = late_publication(monkeypatch, isolated, lambda: desk(isolated).publish())
    view = dispatch(isolated, "admin/desk")
    (item,) = [i for i in view["articles"] if i["id"] == A]
    assert item["with_question"] and "question_scheduled_for" not in item
    assert len(readings) == 2
    assert dispatch(isolated, "admin/desk") == view and len(readings) == 3


def test_it_is_read_again_only_once(isolated, ready, monkeypatch):
    """The second answer is given as it is, even if yet another issue was faster."""
    decide(isolated, "approve_both")
    move(isolated, 7, 5)
    old, readings = desk(isolated).found(), []
    desk(isolated).publish()
    found = Desk.found

    def behind(self):
        if sys._getframe(1).f_code.co_name != "dashboard":
            return found(self)
        readings.append(1)
        return deepcopy(old)

    monkeypatch.setattr(Desk, "found", behind)
    assert whole(isolated)[2][A][0] == "APPROVED" and len(readings) == 2


@pytest.mark.parametrize("ids", [None, "x", [None, {}, 1], [None], ["0" * 64, {}]])
def test_a_damaged_issue_does_not_stop_the_answer(isolated, ready, monkeypatch, contract, ids):
    """How many of the supplement it published is then unknown, which is not none."""
    more(isolated, ("READY", dict(replay=True)))
    key = "0" * 64
    for each in (A, key):
        decide(isolated, key=each)
    publish(isolated)
    assert whole(isolated)[1] == dict(drafts=1, approved=1, published=1)
    store = desk(isolated).store
    store.commit(dict(store.get("ISSUE", str(DUE_DAY)), ids=ids, question_updates=ids))
    # Stage 4: readers use READ#ISSUE, so damaging SIM#ISSUE leaves READ#ISSUE intact;
    # damaging READ#ISSUE as well hides all articles fail-closed without stopping admin/desk.
    from pjt03.adapters.dynamo import pack
    from pjt03.daily.read_model import read_pk

    issue_pk = read_pk(store.target["ledger"], "ISSUE")
    read_issue = store.get(issue_pk, str(DUE_DAY))
    damaged_read = dict(read_issue, pk=issue_pk, ids=ids, question_updates=ids)
    store.client.put_item(TableName=store.table, Item=pack(damaged_read))
    readings = late_publication(monkeypatch, isolated)
    row, supplement, listed, visible = whole(isolated)
    assert row[: len(FIELDS)] == [3, 2, 0, 0, 2] and len(readings) == 1
    assert supplement == dict(drafts=1, approved=1, published=None)
    assert {k: v[0] for k, v in listed.items()} == {A: "PUBLISHED", B: "READY", key: "PUBLISHED"}
    assert visible == 0  # Strict READ#ISSUE validation rejects damaged ids fail-closed.
    contract.validate(dispatch(isolated, "admin/desk"))
