"""Synthetic owner release with a successful check but no usable quiz."""

import json
from copy import deepcopy

import pytest
from test_early_discovery import request_draft, services
from test_early_operations import isolated as isolated
from test_operations import call, wake
from test_operations import env as env

from pjt03.adapters.dynamo import Conflict
from pjt03.common.config import Hold, digest, encoded
from pjt03.daily import early
from pjt03.daily.approval import proof_binding
from pjt03.daily.desk import Desk
from pjt03.operations.quiz_fill import fill_question


@pytest.fixture
def proposal(isolated, monkeypatch):
    store, clock = isolated
    calls, get, search = services(isolated, monkeypatch, empty=True)
    assert wake(isolated) == "WAITING"
    request_draft(isolated, call(isolated, "admin/discovery"))
    clock.at = early.START.replace(hour=18, minute=3)
    enqueue = Desk.enqueue
    questions = []

    def without_question(desk, day, event, record, *, release, **kwargs):
        questions.append(record.pop("question"))
        release["editor_proposal"] = True
        return enqueue(desk, day, event, record, release=release, **kwargs)

    monkeypatch.setattr(Desk, "enqueue", without_question)
    assert wake(isolated) == "DONE"
    (row,) = store.query("NEWS", "")
    assert row["item"]["question"] is None
    (quiz,) = questions
    counts = len(calls), get.call_count, search.call_count
    yield row, json.loads(encoded(quiz))
    assert counts == (len(calls), get.call_count, search.call_count)


def test_fill_preserves_reason_in_decision_only(isolated, proposal):
    store, _ = isolated
    original, quiz = proposal
    key = original["sk"]
    # Retain the initial revision so the operator's optimistic lock still applies.
    get = store.get

    def with_issue(pk, sk):
        row = get(pk, sk)
        if pk == "NEWS" and sk == key and row.get("revision") == 1:
            row["question_issue"] = "QUESTION_OUTPUT_LIMIT"
        return row

    store.get = with_issue
    fill_question(*isolated, key, 1, quiz)
    assert "question_issue" not in get("NEWS", key)
    assert get("DECISION#" + key, "V#1")["previous_issue"] == "QUESTION_OUTPUT_LIMIT"


def test_fill_keeps_proof_and_requires_fresh_approval(isolated, proposal):
    store, _ = isolated
    original, quiz = proposal
    key = original["sk"]
    assert fill_question(*isolated, key, 1, quiz) == dict(state="READY", revision=2)
    row = store.get("NEWS", key)
    assert proof_binding(row) == original["proof_binding"]
    assert row == dict(
        original,
        revision=2,
        item=dict(original["item"], question=quiz),
        operator_log=row["operator_log"],
    )
    (entry,) = row["operator_log"]
    assert entry["action"] == "edit_question" and entry["human"] == "unknown"
    log = store.get("DECISION#" + key, "V#1")
    assert log["origin"] == "owner_iam"
    assert log["before"] == digest(encoded(original["item"]))
    assert log["after"] == digest(encoded(row["item"]))
    assert quiz["rationale"].encode() not in encoded(log)
    assert not call(isolated, "v1/news")["items"]
    for version in (1, 2):
        with pytest.raises(Hold):
            fill_question(*isolated, key, version, quiz)
    approval = dict(id=key, version=1, action="approve_both", confirmed=True, reason="確認済み")
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        call(isolated, "admin/decision", approval)
    call(isolated, "admin/decision", dict(approval, version=2))
    assert store.get("NEWS", key)["with_question"] is True


def test_invalid_quiz_or_late_fill_is_atomic(isolated, proposal):
    store, clock = isolated
    row, quiz = proposal
    key = row["sk"]
    hinted = deepcopy(quiz)
    hinted["choices"][quiz["answer"][0]] = row["item"]["explanation"]
    for invalid, reason in [
        (dict(quiz, topic="other"), "TOPIC_MISMATCH"),
        (dict(quiz, answer=[True, 2]), "BAD_REFERENCE"),
        (dict(quiz, reasons=["同じ"] * 3), "INVALID_OPTIONS"),
        (dict(quiz, rationale="説明 https://example.org"), "UNSAFE_TEXT"),
        (dict(quiz, extra=1), "INVALID_OUTPUT"),
        (hinted, "ANSWER_HINT"),
    ]:
        with pytest.raises(Hold, match=reason):
            fill_question(*isolated, key, 1, invalid)
    clock.at = early.START.replace(day=17, hour=6, minute=45)
    with pytest.raises(Hold, match="WINDOW_CLOSED"):
        fill_question(*isolated, key, 1, quiz)
    assert store.get("NEWS", key) == row
    assert not list(store.query("DECISION#" + key, ""))


def test_only_untouched_editor_proposal(isolated, proposal, monkeypatch):
    store, _ = isolated
    row, quiz = proposal
    key = row["sk"]
    get = store.get
    for change in (
        dict(release=dict(row["release"], editor_proposal=False)),
        dict(state="HELD"),
        dict(state="APPROVED"),
        dict(state="PUBLISHED"),
        dict(state="REJECTED"),
        dict(retired_hash="retired"),
        dict(seal="approved"),
        dict(item=dict(row["item"], question=quiz)),
        dict(item=dict(row["item"], summary="変更")),
        dict(evidence=dict(row["evidence"], facts=[])),
        dict(selection=dict(row["selection"], primary=99)),
        dict(proof_binding="changed"),
    ):

        def changed(pk, sk, change=change):
            return dict(row, **change) if (pk, sk) == ("NEWS", key) else get(pk, sk)

        monkeypatch.setattr(store, "get", changed)
        with pytest.raises(Hold):
            fill_question(*isolated, key, 1, quiz)
    assert get("NEWS", key) == row
    assert not list(store.query("DECISION#" + key, ""))


@pytest.mark.parametrize("race", ["approval", "revoke"])
def test_racing_change_cannot_leave_quiz_or_audit(isolated, proposal, monkeypatch, race):
    store, _ = isolated
    row, quiz = proposal
    key = row["sk"]
    commit = store.commit

    def concurrent(*rows, **kwargs):
        if race == "approval":
            commit(dict(row, state="APPROVED"))
        else:
            commit(dict(store.get("SETUP", "READY"), release_grants={}))
        commit(*rows, **kwargs)

    monkeypatch.setattr(store, "commit", concurrent)
    with pytest.raises(Conflict):
        fill_question(*isolated, key, 1, quiz)
    assert store.get("NEWS", key)["item"]["question"] is None
    assert not list(store.query("DECISION#" + key, ""))


def test_changed_evidence_pin_rejected(isolated, proposal):
    store, _ = isolated
    row, quiz = proposal
    key = row["sk"]
    pin = store.get("EVIDENCE#" + row["due"], key)
    store.commit(dict(pin, checksum="changed"))
    with pytest.raises(Hold, match="EVIDENCE_CHANGED"):
        fill_question(*isolated, key, 1, quiz)
    assert store.get("NEWS", key) == row
    assert not list(store.query("DECISION#" + key, ""))


def test_daily_ledger_denied(env):
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        fill_question(*env, "item", 1, {})
