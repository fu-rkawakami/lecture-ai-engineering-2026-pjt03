"""The counts of a pinned ledger follow the approvals that still hold. Synthetic articles only."""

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
from pjt03.operations import shared_run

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
    admin, client, read = Desk.admin, isolated[0].client, []
    query = client.query

    def then_approve(self, *args):
        result = admin(self, *args)
        monkeypatch.setattr(Desk, "admin", admin)
        decide(isolated, "approve_both")
        return result

    def count(**kwargs):
        if kwargs["ExpressionAttributeValues"][":pk"]["S"].endswith("#NEWS"):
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
