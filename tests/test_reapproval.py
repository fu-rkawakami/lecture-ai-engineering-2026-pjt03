"""An approval for an earlier target is offered again, never repaired. Synthetic articles only."""

import json
from copy import deepcopy
from datetime import datetime, timedelta

import pytest
import test_six_articles as six
from manual_case import RUN, begin, current, inputs, pin
from test_admin_openapi import contract as contract
from test_approval_target import (
    NEXT,
    NEXT_DAY,
    TARGET,
    A,
    B,
    allow_carry,
    before_write,
    between,
    counter,
    decide,
    desk,
    move,
    news,
    prepare,
    publish,
    publisher,
    rename_run,
    save,
    set_deadline,
)
from test_approval_target import ready as ready
from test_early_harvest import ir
from test_early_operations import isolated as isolated
from test_ledger_pin import change, table
from test_manual_visibility import DUE_DAY, END, NOW
from test_operations import dispatch, mock_services
from test_operations import env as env

from pjt03.adapters import models
from pjt03.adapters.dynamo import Conflict
from pjt03.common.clock import millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.daily import desk as desk_module
from pjt03.daily import quality, reapproval
from pjt03.daily.approval import article_seal, is_approved, proof_binding
from pjt03.daily.desk import decision_key, minute
from pjt03.operations import fulltext, manual, shared_run

MOVED = dict(TARGET, run=NEXT)
OTHER = "d" * 32


def shown(isolated, key=A):
    return {i["id"]: i for i in dispatch(isolated, "admin/desk")["articles"]}.get(key)


def offer(isolated, key=A):
    return shown(isolated, key).get("reapproval")


def request(isolated, action="approve", key=A, **changes):
    """What the screen sends after its own final check. None leaves a field out."""
    row = shown(isolated, key)
    body = dict(
        id=key,
        version=row["version"],
        action=action,
        reason="架空の再確認",
        confirmed=True,
        confirmed_article_format="legacy",
        reapproval_confirmation=row["reapproval"]["confirmation"],
    )
    return {k: v for k, v in (body | changes).items() if v is not None}


def send(isolated, body):
    return dispatch(isolated, "admin/decision", body)


def again(isolated, action="approve", key=A, **changes):
    return send(isolated, request(isolated, action, key, **changes))


def log_of(isolated, version, key=A):
    """The saved decision about that version, with its full key."""
    store = desk(isolated).store
    name = decision_key(store, key, version)
    return store.get(name["pk"], name["sk"])


def moved(isolated, action="approve", keys=(A,)):
    for key in keys:
        decide(isolated, action, key)
    rename_run(isolated)


def test_the_offer_and_the_second_approval(isolated, ready, contract):
    decide(isolated, "approve_both")
    decide(isolated, key=B)
    assert offer(isolated) is None
    rename_run(isolated)
    old = news(isolated)
    view = dispatch(isolated, "admin/desk")
    contract.validate(view)
    item = shown(isolated)
    assert (item["state"], item["publication_day"]) == ("APPROVED", None)
    assert not {"warnings", "approval_closed"} & item.keys()
    given = item["reapproval"]
    assert given == dict(
        reason="TARGET_CHANGED",
        confirmation=given["confirmation"],
        first_day=str(DUE_DAY),
        last_day=str(DUE_DAY + timedelta(days=2)),
        approve_by=f"{DUE_DAY}T06:45:00+09:00",
        valid_until=END.replace(microsecond=0).astimezone(minute(DUE_DAY, 0).tzinfo).isoformat(),
    )
    # Reading again changes nothing, whichever clock has moved.
    isolated[1].at = NOW + timedelta(minutes=5)
    move(isolated, 6, 45)
    assert offer(isolated) == given
    edition = item["edition"]
    again(isolated, "approve_both", review=dict(seconds=40, human="unknown"))
    row = news(isolated)
    assert row["approval"] == dict(
        target=MOVED,
        first=given["first_day"],
        last=given["last_day"],
        at=millis(isolated[1].at),
        until=millis(END),
    )
    assert is_approved(row) and row["with_question"] and "proof_binding" not in row
    assert row["revision"] == old["revision"] + 1
    assert row["approved_at"] == millis(minute(DUE_DAY, 6, 45)) > old["approved_at"]
    item = shown(isolated)
    assert "reapproval" not in item and item["publication_day"] == str(DUE_DAY)
    assert item["edition"] == edition
    entries = [(e["version"], e["action"], e["seconds"], e["human"]) for e in item["history"]]
    assert entries[-1] == (old["revision"], "approve_both", 40, "unknown")
    log = log_of(isolated, old["revision"])
    assert log["reapproval"] == dict(
        reason="TARGET_CHANGED",
        confirmation=given["confirmation"],
        previous={k: old[k] for k in ("seal", "approved_at", "with_question", "approval")},
    )
    assert (log["seal"], log["approval"]) == (row["seal"], row["approval"])
    assert log["proof"] == proof_binding(row)
    first = log_of(isolated, old["revision"] - 1)
    assert first["proof"] == log["proof"] and "reapproval" not in first
    assert counter(isolated) == 3
    assert publish(isolated)["ids"] == [A]  # The other one was not approved again.


@pytest.mark.parametrize("question", [False, True])
def test_an_approval_from_before_the_pin(isolated, monkeypatch, question):
    prepare(isolated, monkeypatch, pinned=False)
    decide(isolated)
    if question:
        decide(isolated, "approve_question")
    version = news(isolated)["revision"]
    assert "reapproval" not in shown(isolated)
    assert not {"proof", "real_at", "approval"} & log_of(isolated, version - 1).keys()
    pin(isolated, monkeypatch, current(isolated))
    assert offer(isolated)["reason"] == "TARGET_CHANGED"
    again(isolated)
    row = news(isolated)
    assert row["approval"]["target"] == TARGET and not row["with_question"]
    assert publish(isolated)["ids"] == [A]


def test_the_ledgers_before_the_pin_never_look_for_one(isolated, monkeypatch):
    """No other answer, no other reading and no other record than before."""
    prepare(isolated, monkeypatch, pinned=False)
    decide(isolated)
    client, reads = isolated[0].client, []
    get, query = client.get_item, client.query
    monkeypatch.setattr(client, "get_item", lambda **kw: reads.append(kw) or get(**kw))
    monkeypatch.setattr(client, "query", lambda **kw: reads.append(kw) or query(**kw))
    monkeypatch.setattr(reapproval, "_backed", lambda *a: pytest.fail("looked for a reapproval"))
    assert "reapproval" not in shown(isolated)
    assert not [r for r in reads if "DECISION" in str(r)]
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        decide(isolated)
    body = dict(id=A, version=news(isolated)["revision"], action="approve", reason="架空")
    body.update(confirmed=True, confirmed_article_format="legacy")
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        send(isolated, dict(body, reapproval_confirmation="0" * 64))


def test_an_old_draft_without_a_point_to_discuss(isolated, ready):
    """It has no format to confirm, whether or not it has a question. The check is still needed."""
    store = desk(isolated).store
    row = store.get("NEWS", A)
    del row["item"]["discussion"]
    row["proof_binding"] = proof_binding(row)
    store.commit(row)
    plain = dict(id=A, version=news(isolated)["revision"], action="approve_both", reason="架空")
    send(isolated, dict(plain, confirmed=False))
    rename_run(isolated)
    for changes in (dict(confirmed=False), dict(confirmed_article_format="legacy")):
        with pytest.raises(Hold):
            again(isolated, **(dict(confirmed_article_format=None) | changes))
    again(isolated, "approve_both", confirmed_article_format=None)
    assert publish(isolated)["ids"] == [A] and news(isolated)["with_question"]


@pytest.mark.parametrize("action", ["approve", "approve_both"])
def test_the_question_is_decided_again(isolated, ready, action):
    moved(isolated, "approve_both")
    again(isolated, action)
    assert news(isolated)["with_question"] is (action == "approve_both")
    assert publish(isolated)["ids"] == [A]
    public = dispatch(isolated, "v1/news/" + A)
    assert ("question" in json.dumps(public)) or action == "approve"


@pytest.mark.parametrize(
    "changes, error",
    [
        (dict(reapproval_confirmation=None), "REVISION_MISMATCH"),  # A screen from before this.
        (dict(reapproval_confirmation="0" * 64), "REVISION_MISMATCH"),
        (dict(confirmed=False), "REVIEW_REQUIRED"),
        (dict(confirmed_article_format=None), "REVIEW_REQUIRED"),
        (dict(confirmed_article_format="six"), "REVIEW_REQUIRED"),
        (dict(action="approve_question", confirmed_article_format=None), "REVIEW_REQUIRED"),
        (dict(action="reject", confirmed_article_format=None), "REVIEW_REQUIRED"),
        (dict(action="hide", confirmed_article_format=None), "REVIEW_REQUIRED"),
        (dict(action="rewrite", confirmed_article_format=None), "REVIEW_REQUIRED"),
        (dict(action="approve_question", confirmed_article_format=None) | dict.fromkeys(
            ["reapproval_confirmation"]), "PERMISSION_CHANGED"),
        (dict(action="reject", confirmed_article_format=None) | dict.fromkeys(
            ["reapproval_confirmation"]), "REVISION_MISMATCH"),
        (dict(version=1), "REVISION_MISMATCH"),
        (dict(warning_reviews=[]), "INVALID_ACTION"),
        (dict(extra=1), None),
        *[(dict(reapproval_confirmation=v), ValueError) for v in (1, "", "x", "A" * 64, ["0" * 64])],
        (dict(review=dict(seconds=1, human="correct")), ValueError),
        (dict(review=dict(seconds=1, human="error")), ValueError),
        (dict(review=dict(seconds=-1, human="unknown")), ValueError),
    ],
)  # fmt: skip
def test_what_is_not_this_confirmation_is_refused(isolated, ready, changes, error):
    moved(isolated)
    before, calls = news(isolated), counter(isolated)
    body = request(isolated, **changes)
    with pytest.raises(ValueError) as caught:
        send(isolated, body)
    # A Hold is answered with 409, any other ValueError with 400.
    assert isinstance(caught.value, Hold) is (error is not ValueError)
    if type(error) is str:
        assert caught.value.reason == error
    assert news(isolated) == before and counter(isolated) == calls


def test_an_assessment_never_takes_a_confirmation(isolated, ready, monkeypatch):
    """It goes another way than the decisions, so the entrance refuses it."""
    moved(isolated)
    reached = []
    monkeypatch.setattr(quality, "assess", lambda *args: reached.append(args))
    body = request(isolated, "assess", confirmed_article_format=None)
    with pytest.raises(Hold, match="REVIEW_REQUIRED"):
        send(isolated, body)
    with pytest.raises(ValueError) as caught:  # The form is checked first, as everywhere.
        send(isolated, dict(body, reapproval_confirmation="x"))
    assert not isinstance(caught.value, Hold) and not reached
    send(isolated, {k: v for k, v in body.items() if k != "reapproval_confirmation"})
    assert len(reached) == 1


@pytest.mark.parametrize("action", ["approve_question", "reject", "hide", "rewrite"])
def test_the_desk_itself_refuses_it_for_other_decisions(isolated, ready, action):
    moved(isolated)
    body, before = request(isolated, action, confirmed_article_format=None), news(isolated)
    with pytest.raises(Hold, match="REVIEW_REQUIRED"):
        desk(isolated).decide(**body)
    assert news(isolated) == before


def test_a_first_approval_never_takes_a_confirmation(isolated, ready):
    moved(isolated)
    body = request(isolated)
    row = shown(isolated, B)
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        send(isolated, dict(body, id=B, version=row["version"]))
    assert news(isolated, B)["state"] == "READY"
    # Nor does the confirmation of one article serve another.
    desk_row = request(isolated)["reapproval_confirmation"]
    change(isolated[0], *manual.CURRENT, run_id=RUN)
    decide(isolated, key=B)
    rename_run(isolated)
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        again(isolated, key=B, reapproval_confirmation=desk_row)


def test_an_answer_that_got_lost_is_found_in_the_history(isolated, ready):
    moved(isolated)
    body = request(isolated)
    send(isolated, body)
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        send(isolated, body)
    last = shown(isolated)["history"][-1]
    assert (last["version"], last["action"]) == (body["version"], "approve")


def finish(isolated, day):
    """As if the issue of that day had been saved for this target."""
    store = desk(isolated).store
    grant = store.get("SETUP", "READY")["grant"]
    store.commit(
        dict(
            pk="ISSUE",
            sk=str(day),
            grant=grant,
            ids=[],
            seals=[],
            at=1,
            pending=0,
            target=store.target,
        )
    )


@pytest.mark.parametrize("case", ["first", "end", "until_ms", "target", "version", "approval"])
def test_conditions_changed_since_they_were_shown(isolated, monkeypatch, case):
    prepare(isolated, monkeypatch)
    moved(isolated)
    body, before = request(isolated), offer(isolated)
    if case == "first":
        finish(isolated, DUE_DAY)
    elif case in ("end", "until_ms"):
        by = dict(end=86_400, until_ms=0)[case]
        end = NOW + timedelta(days=20)
        monkeypatch.setattr(
            "pjt03.operations.releases.publication_end",
            lambda *a, **kw: millis(end) if by else millis(END) + 1,
        )
    elif case == "target":
        change(isolated[0], *manual.CURRENT, run_id=OTHER)
    elif case == "approval":  # The same version and text, but approved on other terms.
        row = news(isolated)
        row["approved_at"] += 1
        row["seal"] = article_seal(row)
        log = log_of(isolated, row["revision"] - 1)
        desk(isolated).store.commit(dict(log, seal=row["seal"]))
        save(desk(isolated).store, row)
    else:
        row = news(isolated)
        row["operator_log"].append(dict(row["operator_log"][-1], version=row["revision"]))
        store = desk(isolated).store
        log = log_of(isolated, row["revision"] - 1)
        name = decision_key(store, A, row["revision"])
        store.commit(row, {**{k: v for k, v in log.items() if k != "revision"}, **name})
        body["version"] += 1
    after = offer(isolated)
    assert after["confirmation"] != before["confirmation"]
    same = {k: v for k, v in after.items() if k != "confirmation"} == {
        k: v for k, v in before.items() if k != "confirmation"
    }
    assert same is (case not in ("first", "end"))  # Shown in seconds, compared in full.
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        send(isolated, body)
    assert news(isolated)["approval"]["target"] == TARGET
    again(isolated)
    assert news(isolated)["state"] == "APPROVED"


@pytest.mark.parametrize("carried", [False, True])
def test_the_time_to_approve_is_never_extended(isolated, ready, carried):
    """A waiting draft may be carried over. An approved one keeps its own end."""
    if carried:
        allow_carry(isolated, A)
        allow_carry(isolated, B)
    moved(isolated)
    move(isolated, 6, 45)
    given = offer(isolated)
    assert given["approve_by"] == minute(DUE_DAY, 6, 45).isoformat()
    assert given["last_day"] == str(NEXT_DAY if carried else DUE_DAY + timedelta(days=2))
    body = request(isolated)
    move(isolated, 6, 46)
    assert offer(isolated) is None
    if carried:
        assert shown(isolated, B)["approval_last"] == str(NEXT_DAY)
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        send(isolated, body)
    decide(isolated, "hide")  # Taking it down never depends on any of this.
    assert news(isolated)["state"] == "HIDDEN"


def test_the_real_end_passes_while_the_business_clock_stands_still(isolated, monkeypatch):
    soon = NOW + timedelta(hours=1, milliseconds=900)
    prepare(isolated, monkeypatch, ends=(soon, END))
    moved(isolated)
    body, given = request(isolated), offer(isolated)
    assert datetime.fromisoformat(given["valid_until"]) == soon.replace(microsecond=0)
    isolated[1].at = soon
    assert shown(isolated) is None
    with pytest.raises(Hold):
        send(isolated, body)
    isolated[1].at = soon.replace(microsecond=0) - timedelta(milliseconds=1)
    assert offer(isolated) == given
    send(isolated, body)
    assert news(isolated)["approval"]["until"] == millis(soon.replace(microsecond=0))


def test_the_list_and_the_decision_close_at_the_second_that_is_shown(isolated, ready, monkeypatch):
    """Some ends are not whole seconds. The screen compares its clock with what it was given."""
    soon = NOW + timedelta(hours=1, milliseconds=900)
    monkeypatch.setattr("pjt03.operations.releases.publication_end", lambda *a, **kw: millis(soon))
    moved(isolated)
    body, given = request(isolated), offer(isolated)
    end = soon.replace(microsecond=0)
    assert datetime.fromisoformat(given["valid_until"]) == end
    for late in (soon, soon - timedelta(milliseconds=1), end):
        isolated[1].at = late
        assert shown(isolated) and offer(isolated) is None
        with pytest.raises(Hold, match="REVISION_MISMATCH"):
            send(isolated, body)
    isolated[1].at = end - timedelta(milliseconds=1)
    assert offer(isolated) == given
    send(isolated, body)
    assert news(isolated)["approval"]["until"] == millis(soon)


def full_text(isolated, publish):
    """The real permission to publish the whole page, registered as the owner does."""
    store = desk(isolated).store
    row, setup = store.get("NEWS", A), store.get("SETUP", "READY")
    rights, version = row["release"]["rights"], "e" * 64
    until = millis(NOW + timedelta(days=10))
    fulltext.register(
        setup,
        "gcp",
        A,
        version,
        "https://docs.cloud.google.com/gemini/platform/example",
        minute(DUE_DAY, 0),  # Both clocks must be past the time of issue.
        basis="架空の許可",
        fetch_until=until,
        store_until=until,
        ai_until=until,
        publish_until=millis(publish),
        checked=True,
        owner_approved=True,
    )
    rights["version"] = row["release"]["version"] = row["evidence"]["source_version"] = version
    fulltext.bind(setup, rights)
    row["proof_binding"] = proof_binding(row)
    setup["release_grants"][rights["approval"]] = digest(encoded(rights))
    store.commit(row, setup)


@pytest.mark.parametrize("source", ["official", "full_text", "paper"])
@pytest.mark.parametrize("late", [0, 300])
def test_nothing_is_saved_from_the_second_that_was_shown(isolated, monkeypatch, source, late):
    """With the real end of each kind. It passes after the last check and before the write."""
    key, soon = A, NOW + timedelta(hours=1, milliseconds=900)
    if source == "paper":
        key = paper(isolated, monkeypatch)["id"]
    else:
        prepare(isolated, monkeypatch, ends=(soon if source == "official" else END, END))
        if source == "full_text":
            full_text(isolated, soon)
    moved(isolated, keys=(key,))
    body, given, before = request(isolated, key=key), offer(isolated, key), news(isolated, key)
    end = datetime.fromisoformat(given["valid_until"])
    assert source == "paper" or end == soon.replace(microsecond=0)
    isolated[1].at = end - timedelta(milliseconds=1)
    commit = desk_module.Desk._commit

    def then_end(self, *rows, **options):
        isolated[1].at = end + timedelta(milliseconds=late)
        return commit(self, *rows, **options)

    monkeypatch.setattr(desk_module.Desk, "_commit", then_end)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        send(isolated, body)
    monkeypatch.setattr(desk_module.Desk, "_commit", commit)
    isolated[1].at = end - timedelta(milliseconds=1)
    assert news(isolated, key) == before
    send(isolated, body)


@pytest.mark.parametrize(
    "case",
    [
        "ended",
        "later",
        "no_target",
        "text",
        "none",
        "seal",
        "no_facts",
        "no_reference",
        "expired",
        "retired",
        "rights",
        "grants",
        "source",
        "until",
        "published_age",
        "state",
    ],
)
def test_an_approval_that_cannot_be_given_again(isolated, ready, case):
    """Most would be refused for the first approval, too. None of them is repaired."""
    moved(isolated)
    body = request(isolated)
    store = desk(isolated).store
    row, setup = store.get("NEWS", A), store.get("SETUP", "READY")
    rights = row["release"]["rights"]
    signed = True
    if case in ("ended", "later", "no_target"):
        row["approval"].update(
            dict(
                ended=dict(target=MOVED, until=millis(NOW)),
                later=dict(target=MOVED, first=str(NEXT_DAY)),
                no_target=dict(target=None),
            )[case]
        )
        log = log_of(isolated, row["revision"] - 1)
        store.commit(dict(log, approval=row["approval"]))
    elif case in ("text", "none"):
        row["approval"] = "x" if case == "text" else None
    elif case == "seal":
        row["item"]["summary"] += "追記"
        signed = False
    elif case == "no_facts":
        row["evidence"]["facts"] = []
    elif case == "no_reference":
        row["evidence"]["reference"] = ""
    elif case == "expired":
        row["expired"] = True
    elif case == "retired":
        row["retired_hash"] = "0" * 64
    elif case == "rights":
        rights["basis"] = "https://example.org/b"
        setup["release_grants"][rights["approval"]] = digest(encoded(rights))
    elif case == "grants":
        setup["release_grants"][rights["approval"]] = digest(encoded(dict(rights, basis="other")))
    elif case == "source":
        setup["primary_approvals"].remove(rights["approval"])
    elif case == "until":
        row["review_until"] = rights["review_until"] = millis(minute(DUE_DAY, 0)) // 1000
        setup["release_grants"][rights["approval"]] = digest(encoded(rights))
    elif case == "published_age":
        row["published_at"] -= 80 * 3600_000
    else:
        row["state"] = "HIDDEN"
    if signed:
        row["seal"] = article_seal(row)
        if case not in ("rights", "text", "none"):
            log = log_of(isolated, row["revision"] - 1)
            kept = {"seal": row["seal"], "proof": proof_binding(row), "approval": row["approval"]}
            store.commit(dict(log, **kept))
    store.commit(setup)
    save(store, row)
    before = news(isolated)
    assert "reapproval" not in (shown(isolated) or {})
    with pytest.raises(Hold):
        send(isolated, body)
    assert news(isolated) == before
    if case != "state":  # Whatever is broken or withdrawn, it can be taken down.
        decide(isolated, "hide")
        assert news(isolated)["state"] == "HIDDEN"


def test_the_offer_survives_an_honest_resigning(isolated, ready):
    """The control of the cases above: the same rewriting alone changes no answer."""
    moved(isolated)
    store = desk(isolated).store
    row = store.get("NEWS", A)
    row["item"]["summary"] += "追記"
    row["seal"] = article_seal(row)
    log = log_of(isolated, row["revision"] - 1)
    store.commit(dict(log, seal=row["seal"], proof=proof_binding(row)))
    save(store, row)
    assert offer(isolated)


@pytest.mark.parametrize(
    "case",
    [
        "no_log",
        "action",
        "grant",
        "seal",
        "proof",
        "approval",
        "no_approval",
        "no_history",
        "other_history",
        "gap",
        "rejected_since",
        "saved_since",
    ],
)
def test_a_history_that_does_not_explain_the_approval(isolated, ready, case):
    decide(isolated)
    decide(isolated, "approve_question")
    rename_run(isolated)
    body = request(isolated)
    store = desk(isolated).store
    row = store.get("NEWS", A)
    first, last = (log_of(isolated, row["revision"] - n) for n in (2, 1))
    entries = row["operator_log"]
    if case == "no_log":
        store.client.delete_item(TableName=store.table, Key=store.key(first["pk"], first["sk"]))
    elif case in ("action", "grant", "proof", "approval"):
        bad = dict(
            action="approve_both",
            grant="0" * 64,
            proof="0" * 64,
            approval=dict(first["approval"], last="9999-12-31"),
        )
        store.commit(dict(first, **{case: bad[case]}))
    elif case == "seal":
        store.commit(dict(last, seal=first["seal"]))
    elif case == "no_approval":
        store.commit({k: v for k, v in first.items() if k != "approval"})
    elif case == "no_history":
        row.pop("operator_log")
    elif case == "other_history":
        row["operator_log"] = [dict(e, action="approve_question") for e in entries]
    elif case == "gap":
        row["operator_log"] = [dict(entries[0], version=entries[0]["version"] - 1), entries[1]]
        name = decision_key(store, A, entries[0]["version"] - 1)
        copy = {k: v for k, v in first.items() if k != "revision"}
        store.commit({**copy, **name})
    elif case == "rejected_since":
        row["operator_log"] = [entries[0], dict(entries[1], action="reject")]
        store.commit(dict(last, action="reject"))
    if case == "saved_since":  # A later version that no decision explains.
        store.commit(row)
        body["version"] += 1
    else:
        save(store, row)
    assert shown(isolated)["state"] == "APPROVED" and offer(isolated) is None
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        send(isolated, body)
    decide(isolated, "hide")


@pytest.mark.parametrize("bad", [-(10**18), -1, 0, True, "1", None, 10**18])
def test_a_damaged_version_stays_with_its_article(isolated, ready, bad):
    """However far it is from the saved one, the rest of the list is shown."""
    moved(isolated, keys=(A, B))
    store = desk(isolated).store
    row = store.get("NEWS", A)
    row["operator_log"][-1]["version"] = bad
    save(store, row)
    assert shown(isolated)["state"] == "APPROVED" and offer(isolated) is None
    assert offer(isolated, B)
    decide(isolated, "hide")


def test_every_version_since_the_approval_is_checked(isolated, ready):
    decide(isolated)
    decide(isolated, "approve_question")
    rename_run(isolated)
    assert offer(isolated)
    store = desk(isolated).store
    for bad in (-(10**18), 1, 3, True):
        row = store.get("NEWS", A)
        row["operator_log"][-1]["version"] = bad
        save(store, row)
        assert offer(isolated) is None


def test_a_decision_hidden_behind_another_is_noticed(isolated, monkeypatch):
    """Each one names a saved decision, and their number is right. One is never looked at."""
    key = paper(isolated, monkeypatch)["id"]
    decide(isolated, "approve_both", key)
    edit_question(isolated, key)
    edit_question(isolated, key)
    rename_run(isolated)
    assert offer(isolated, key)
    row = news(isolated, key)
    entries = row["operator_log"]
    entries[-2]["version"] = entries[-1]["version"]
    save(desk(isolated).store, row)
    assert shown(isolated, key)["state"] == "APPROVED" and offer(isolated, key) is None


def test_the_store_failing_is_not_an_answer(isolated, ready, monkeypatch):
    from botocore.exceptions import ReadTimeoutError

    moved(isolated)
    client = isolated[0].client
    get = client.get_item

    def fail(**kw):
        if "DECISION" in str(kw["Key"]):
            raise ReadTimeoutError(endpoint_url="https://example.invalid")
        return get(**kw)

    monkeypatch.setattr(client, "get_item", fail)
    with pytest.raises(ReadTimeoutError):
        shown(isolated)


# ---- Together with other operations


def test_a_second_approval_after_the_selection_is_not_left_out(isolated, ready, monkeypatch):
    moved(isolated, keys=(A, B))
    again(isolated, key=B)
    set_time = counter(isolated)
    target = publisher(isolated)
    before_write(monkeypatch, lambda: again(isolated))
    with pytest.raises(Conflict):
        target.publish()
    assert counter(isolated) == set_time + 1
    assert not desk(isolated).store.get("ISSUE", str(DUE_DAY))
    assert sorted(target.publish()["ids"]) == [A, B]


def test_moving_on_includes_a_second_approval_saved_meanwhile(isolated, ready, monkeypatch):
    move(isolated, 20, day=DUE_DAY - timedelta(days=1))
    moved(isolated)
    between(monkeypatch, lambda: again(isolated))
    shared_run.advance(current(isolated), DUE_DAY)
    assert desk(isolated).store.get("ISSUE", str(DUE_DAY))["ids"] == [A]


@pytest.mark.parametrize("approval_first", [False, True])
def test_a_carried_article_meets_the_issue_of_the_following_day(
    isolated, ready, monkeypatch, approval_first
):
    """Both orders again, when this morning is final already."""
    allow_carry(isolated, A)
    moved(isolated)
    finish(isolated, DUE_DAY)
    given, body = offer(isolated), request(isolated)
    assert given["first_day"] == given["last_day"] == str(NEXT_DAY)
    target = publisher(isolated, NEXT_DAY)
    if approval_first:
        before_write(monkeypatch, lambda: send(isolated, body))
        with pytest.raises(Conflict):
            target.publish()
        assert target.publish()["ids"] == [A]
        return
    before_write(monkeypatch, target.publish)
    with pytest.raises(Conflict):
        send(isolated, body)
    assert desk(isolated).store.get("ISSUE", str(NEXT_DAY))["ids"] == []
    assert offer(isolated) is None and news(isolated)["approval"]["target"] == TARGET


def test_moving_past_the_day_removes_the_evidence_and_the_offer(isolated, ready):
    """Only a waiting draft keeps its source text for another day."""
    allow_carry(isolated, A)
    moved(isolated)
    shared_run.advance(current(isolated), NEXT_DAY)
    assert news(isolated)["evidence"]["facts"] == [] and news(isolated)["state"] == "APPROVED"
    assert offer(isolated) is None
    decide(isolated, "hide")


@pytest.mark.parametrize("carried", [False, True])
def test_an_issue_that_became_final_first(isolated, ready, monkeypatch, carried):
    """The other order. Nothing is saved, and a later issue needs another confirmation."""
    if carried:
        allow_carry(isolated, A)
    else:
        set_deadline(isolated, A, millis(minute(DUE_DAY, 8)))  # Only this morning can carry it.
    moved(isolated)
    body, before, calls = request(isolated), news(isolated), counter(isolated)
    issued = []
    before_write(monkeypatch, lambda: issued.append(publisher(isolated).publish()))
    with pytest.raises(Conflict):
        send(isolated, body)
    assert issued[0]["ids"] == [] and news(isolated) == before and counter(isolated) == calls
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        send(isolated, body)
    if not carried:
        assert offer(isolated) is None
        return
    given = offer(isolated)
    assert given["first_day"] == given["last_day"] == str(NEXT_DAY)
    again(isolated)
    assert publish(isolated, NEXT_DAY)["ids"] == [A]


def test_the_issue_becomes_final_between_the_check_and_the_signature(isolated, ready, monkeypatch):
    """The days that were confirmed are saved, or nothing."""
    allow_carry(isolated, A)
    moved(isolated)
    body, before = request(isolated), news(isolated)
    propose = reapproval.propose

    def then_finish(*args):
        result = propose(*args)
        finish(isolated, DUE_DAY)
        return result

    monkeypatch.setattr(reapproval, "propose", then_finish)
    with pytest.raises(Conflict):
        send(isolated, body)
    assert news(isolated) == before


def test_the_confirmed_end_is_the_one_that_is_saved(isolated, ready, monkeypatch):
    moved(isolated)
    body, propose = request(isolated), reapproval.propose
    end = "pjt03.operations.releases.publication_end"

    def then_extend(*args):
        result = propose(*args)
        monkeypatch.setattr(end, lambda *a, **kw: millis(END + timedelta(days=1)))
        return result

    monkeypatch.setattr(reapproval, "propose", then_extend)
    send(isolated, body)
    assert news(isolated)["approval"]["until"] == millis(END)


@pytest.mark.parametrize("case", ["same", "hide", "edit", "pause", "grant", "run"])
def test_only_one_of_two_operations_wins(isolated, ready, monkeypatch, case):
    base, clock = isolated
    moved(isolated, "approve_both")
    body = request(isolated)

    def other():
        if case == "same":
            again(isolated, "approve_both")
        elif case == "hide":
            decide(isolated, "hide")
        elif case == "edit":
            desk(isolated).store.commit(news(isolated))
        elif case == "pause":
            manual.switch(base, clock, "owner", NEXT, enabled=False)
        elif case == "grant":
            change(desk(isolated).store, "SETUP", "READY", primary_approvals=[])
        else:
            change(base, *manual.CURRENT, run_id=OTHER)

    before_write(monkeypatch, other)
    with pytest.raises(Conflict):
        send(isolated, body)
    (row,) = [r for k, r in table(base).items() if k[0].endswith("#NEWS") and k[1] == A]
    assert row["state"] == ("HIDDEN" if case == "hide" else "APPROVED")
    target = MOVED if case == "same" else TARGET
    assert row["approval"]["target"] == target and row["with_question"]


def test_a_withdrawal_after_a_second_approval(isolated, ready, monkeypatch):
    moved(isolated)
    hide = dict(id=A, version=news(isolated)["revision"], action="hide", reason="架空")
    before_write(monkeypatch, lambda: again(isolated))
    with pytest.raises(Conflict):
        send(isolated, dict(hide, confirmed=False))
    decide(isolated, "hide")
    assert publish(isolated)["ids"] == []


# ---- Papers, whose text and question can be edited


def paper(isolated, monkeypatch, *, legacy=True, pinned=True):
    isolated[1].at = NOW
    run = begin(isolated, monkeypatch)
    shared_run.move(run, minute(run.day, 18, 3))
    store, sim, _ = shared_run.session(current(isolated))
    calls = mock_services(
        (store, sim), monkeypatch, lambda at, **kw: ir(at=at, **kw), legacy=legacy
    )
    if not legacy:
        warned(monkeypatch, calls)
    shared_run.execute(current(isolated), inputs=inputs(current(isolated)))
    if pinned:
        pin(isolated, monkeypatch, current(isolated))
    (item,) = [i for i in dispatch(isolated, "admin/desk")["articles"] if i["state"] == "READY"]
    return item


def edit_question(isolated, key):
    row = news(isolated, key)
    quiz = {k: v for k, v in row["item"]["question"].items() if k != "topic"}
    quiz["situation"] += "架空の追記です。"
    body = dict(id=key, version=row["revision"], kind="question", changes=quiz, reason="架空")
    dispatch(isolated, "admin/edit", body)


def test_an_old_approval_without_a_proof_still_has_its_seal(isolated, monkeypatch):
    prepare(isolated, monkeypatch, pinned=False)
    decide(isolated)
    pin(isolated, monkeypatch, current(isolated))
    assert offer(isolated)
    row = news(isolated)
    row["item"]["summary"] += "追記"
    save(desk(isolated).store, row)
    assert shown(isolated)["state"] == "APPROVED" and offer(isolated) is None


def test_the_confirmation_names_all_of_the_evidence(isolated, monkeypatch):
    """Also what neither the seal nor an old approval had named."""
    prepare(isolated, monkeypatch, pinned=False)
    decide(isolated)
    pin(isolated, monkeypatch, current(isolated))
    body, given = request(isolated), offer(isolated)
    row = news(isolated)
    row["evidence"]["note"] = "架空の追加情報"
    save(desk(isolated).store, row)
    assert is_approved(news(isolated))
    after = offer(isolated)
    assert after == dict(given, confirmation=after["confirmation"]) != given
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        send(isolated, body)


def test_an_edited_question_is_never_taken_as_approved(isolated, monkeypatch):
    """Editing it withdrew its approval, whatever the row says now."""
    key = paper(isolated, monkeypatch)["id"]
    decide(isolated, "approve_both", key)
    edit_question(isolated, key)
    rename_run(isolated)
    assert offer(isolated, key)
    row = news(isolated, key)
    row["with_question"] = True
    row["seal"] = article_seal(row)
    save(desk(isolated).store, row)
    assert is_approved(news(isolated, key)) and offer(isolated, key) is None


@pytest.mark.parametrize("added", [False, True])
@pytest.mark.parametrize("pinned", [False, True])
def test_an_edited_question_needs_the_proof_of_its_article(isolated, monkeypatch, pinned, added):
    """Only the logs after the pin name the article that had been approved."""
    key = paper(isolated, monkeypatch, pinned=pinned)["id"]
    decide(isolated, "approve_both", key)
    edit_question(isolated, key)
    if added:
        decide(isolated, "approve_question", key)
    if pinned:
        rename_run(isolated)
    else:
        pin(isolated, monkeypatch, current(isolated))
    assert bool(offer(isolated, key)) is pinned
    if not pinned:
        return
    body = request(isolated, "approve_both", key)
    last = news(isolated, key)["revision"] - 1
    field = "seal" if added else "after"
    store, log = desk(isolated).store, log_of(isolated, last, key)
    store.commit(dict(log, **{field: "0" * 64}))
    assert offer(isolated, key) is None
    log = log_of(isolated, last, key) | {field: log[field]}
    store.commit(log)
    send(isolated, body)
    assert news(isolated, key)["with_question"]


def test_the_text_can_still_be_edited(isolated, monkeypatch):
    """It leaves the approval and the offer, and waits for the next check."""
    key = paper(isolated, monkeypatch)["id"]
    decide(isolated, "approve_both", key)
    rename_run(isolated)
    item = shown(isolated, key)
    assert item["reapproval"] and item["editable"]
    fields = ("title", "summary", "explanation", "focus", "discussion")
    text = {k: item[k] for k in fields if k in item}
    text["focus"] += "架空の追記です。"
    body = dict(id=key, version=item["version"], kind="article", changes=text, reason="架空")
    dispatch(isolated, "admin/edit", body)
    item = shown(isolated, key)
    assert item["state"] == "RECHECK" and "reapproval" not in item


def warned(monkeypatch, calls):
    """Six fields whose numbers and shortages all need a decision."""
    monkeypatch.setitem(six.SIX, "detail", "評価用の質問を987件変更した。")
    monkeypatch.setitem(six.SIX, "title", "質問を888件集計")
    six.script(monkeypatch, calls)
    reply = models.send_once

    def shortage(route, prompt, data, *args, **kwargs):
        wire = reply(route, prompt, data, *args, **kwargs)
        payload = json.loads(data)
        if "sentences" in payload:
            response = json.loads(wire.body["text"])
            fields = {tag: field for tag, field, _ in payload["sentences"]}
            for claim in response["claims"]:
                if fields[claim["tag"]] == "detail":
                    claim["verdicts"][0].update(verdict="不足", reason="条件が不明。")
            wire.body["text"] = json.dumps(response, ensure_ascii=False)
        return wire

    monkeypatch.setattr(models, "send_once", shortage)


def checks(warnings):
    return [dict(id=w["id"], decision="ok") for w in warnings]


@pytest.fixture(params=[False, True])
def six_paper(request, isolated, monkeypatch):
    """One approved article with warnings, from before the pin and from another run."""
    item = paper(isolated, monkeypatch, legacy=False, pinned=request.param)
    body = dict(six.approval(item), warning_reviews=checks(item["warnings"]))
    send(isolated, body)
    if request.param:
        rename_run(isolated)
    else:
        pin(isolated, monkeypatch, current(isolated))
    return item


def test_every_warning_is_decided_again(isolated, six_paper, contract):
    key, old = six_paper["id"], checks(six_paper["warnings"])
    view = dispatch(isolated, "admin/desk")
    contract.validate(view)
    given = offer(isolated, key)
    assert "warnings" not in shown(isolated, key) and len(given["warnings"]) == len(old) > 1

    def without_id(warnings):
        return [{k: v for k, v in w.items() if k != "id"} for w in warnings]

    assert without_id(given["warnings"]) == without_id(six_paper["warnings"])
    assert not {w["id"] for w in given["warnings"]} & {w["id"] for w in six_paper["warnings"]}
    assert offer(isolated, key) == given
    now = checks(given["warnings"])
    changes = dict(confirmed_article_format="six")
    other = [dict(now[0], id="0" * 64), *now[1:]]
    for bad in (None, old, now[1:], now + now[:1], other, [dict(now[0], decision="fix"), *now[1:]]):
        with pytest.raises(Hold, match="REVIEW_REQUIRED"):
            again(isolated, key=key, warning_reviews=bad, **changes)
    with pytest.raises(Hold, match="REVIEW_REQUIRED"):
        again(isolated, "approve_both", key, **changes)
    again(isolated, key=key, warning_reviews=now[::-1], **changes)
    row = news(isolated, key)
    assert is_approved(row) and shown(isolated, key)["publication_day"]
    assert log_of(isolated, row["revision"] - 1, key)["warning_reviews"] == now[::-1]


def test_a_draft_that_no_longer_matches_its_version(isolated, six_paper):
    key = six_paper["id"]
    row = news(isolated, key)
    row["draft_binding"] = "0" * 64
    save(desk(isolated).store, row)
    assert is_approved(news(isolated, key)) and offer(isolated, key) is None


@pytest.mark.parametrize("case", ["missing", "added", "other", "none", "fix"])
def test_an_old_decision_about_the_warnings_must_be_complete(isolated, six_paper, case):
    key = six_paper["id"]
    assert offer(isolated, key)
    store = desk(isolated).store
    log = log_of(isolated, news(isolated, key)["revision"] - 1, key)
    reviews = log.pop("warning_reviews")
    extra = dict(reviews[0], id="0" * 64)
    bad = dict(
        missing=reviews[1:],
        added=[*reviews, extra],
        other=[extra, *reviews[1:]],
        fix=[dict(reviews[0], decision="fix"), *reviews[1:]],
    )
    store.commit(log if case == "none" else dict(log, warning_reviews=bad[case]))
    assert shown(isolated, key) and offer(isolated, key) is None


@pytest.mark.parametrize("case", ["removed", "added", "swapped", "all"])
def test_warnings_replaced_since_the_approval(isolated, six_paper, case):
    """They are not part of the seal, so only the decision can tell."""
    key = six_paper["id"]
    assert offer(isolated, key)
    store = desk(isolated).store
    row = store.get("NEWS", key)
    refs = row["evidence"]["warning_refs"]
    if case == "removed":
        refs.pop()
    elif case == "added":
        refs.append(deepcopy(refs[0]))
    elif case == "swapped":
        refs[0], refs[1] = refs[1], refs[0]
    else:
        row["evidence"].pop("warning_refs")
    save(store, row)
    assert is_approved(news(isolated, key))
    assert shown(isolated, key) and offer(isolated, key) is None


def test_warnings_replaced_after_they_were_shown(isolated, six_paper, monkeypatch):
    """A confirmation never covers other warnings, even if the history would allow them."""
    key = six_paper["id"]
    given = offer(isolated, key)
    monkeypatch.setattr(reapproval, "_backed", lambda *args: True)
    store = desk(isolated).store
    row = store.get("NEWS", key)
    row["evidence"]["warning_refs"].pop()
    save(store, row)
    after = offer(isolated, key)
    assert len(after["warnings"]) == len(given["warnings"]) - 1
    assert after["confirmation"] != given["confirmation"]
    assert not {w["id"] for w in after["warnings"]} & {w["id"] for w in given["warnings"]}
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        again(
            isolated,
            key=key,
            confirmed_article_format="six",
            warning_reviews=checks(after["warnings"]),
            reapproval_confirmation=given["confirmation"],
        )


def test_the_list_and_the_decision_agree(isolated, ready):
    """Whatever the list has read already, the decision finds the same confirmation."""
    moved(isolated, keys=(A, B))
    board = desk(isolated)
    assert desk_module.NEWS == "NEWS"
    for key in (A, B):
        given = reapproval.propose(board, news(isolated, key), board.now())
        assert given.view == offer(isolated, key)
