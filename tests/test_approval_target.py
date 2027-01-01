"""An approval names who it is for, its issues and its real end. Synthetic articles only."""

from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace

import pytest
from manual_case import RUN, begin, current, inputs, pin
from test_daily_harvest import issue as feed
from test_early_harvest import ir
from test_early_operations import isolated as isolated
from test_ledger_pin import change, table
from test_manual_visibility import DUE_DAY, END, NOW, _build_release_article
from test_operations import dispatch, mock_services
from test_operations import env as env

from pjt03.adapters.dynamo import Conflict, pack
from pjt03.common.clock import millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.daily import desk as desk_module
from pjt03.daily import jobs
from pjt03.daily.approval import (
    applies,
    approved_attachment,
    article_seal,
    is_approved,
    proof_binding,
)
from pjt03.daily.desk import Desk, minute
from pjt03.daily.policy import Permit
from pjt03.daily.publication import prepare_issue
from pjt03.operations import manual, releases, shared_run
from pjt03.operations.owner_window import CURRENT
from pjt03.reader.contract import ApiError

NEXT = "c" * 32
A, B = "a" * 64, "b" * 64
TARGET = dict(ledger=RUN, run=RUN, readers="owner")
NEXT_DAY = DUE_DAY + timedelta(days=1)


def prepare(isolated, monkeypatch, *, ends=(END, END), pinned=True):
    """Two reviewed articles on the business day's first minute. Real time is weeks later."""
    isolated[1].at = NOW
    rows = []

    def build(setup):
        for event, end in zip((A, B), ends, strict=True):
            row = _build_release_article(
                event, grant=setup["grant"], plan=setup["discovery_plan"], state="READY"
            )
            row.update(with_question=False)
            row["release"]["rights"]["until"] = millis(end)
            row["proof_binding"] = proof_binding(row)
            rows.append(row)

    run = begin(isolated, monkeypatch, day=DUE_DAY, setup=build)
    if pinned:
        run = pin(isolated, monkeypatch, run)
    store, _, permit = shared_run.session(run)
    setup = store.get("SETUP", "READY")
    rights = [row["release"]["rights"] for row in rows]
    setup.update(
        primary_approvals=[r["approval"] for r in rights],
        release_grants={r["approval"]: digest(encoded(r)) for r in rights},
    )
    night = dict(pk="NIGHT", sk=str(DUE_DAY), grant=permit.grant, state="DONE")
    store.commit(setup, night, *rows)


@pytest.fixture
def ready(isolated, monkeypatch):
    prepare(isolated, monkeypatch)


def desk(isolated):
    store, sim, permit = shared_run.session(current(isolated))
    return Desk(store, sim, permit)


def news(isolated, key=A):
    return desk(isolated).store.get("NEWS", key)


def decide(isolated, action="approve", key=A, version=None):
    """Through the signed-in entrance, as the screens do."""
    approving = action in ("approve", "approve_both")
    body = dict(
        id=key,
        version=version or news(isolated, key)["revision"],
        action=action,
        reason="架空の判断",
        confirmed=True,
        **({"confirmed_article_format": "legacy"} if approving else {}),
    )
    return dispatch(isolated, "admin/decision", body)


def move(isolated, hour, minutes=0, day=DUE_DAY):
    run = current(isolated)
    if day != run.day:
        change(isolated[0], *CURRENT, day=str(day), manual_now=minute(day, 0).isoformat())
        run = current(isolated)
    shared_run.move(run, minute(day, hour, minutes))


def publish(isolated, day=DUE_DAY):
    move(isolated, 7, 5, day)
    return desk(isolated).publish()


def save(store, row):
    """Store a row as it is, past the checks of a normal write."""
    item = dict(row, pk=store.partition("NEWS"), expires_at=row["retention_until"])
    store.client.put_item(TableName=store.table, Item=pack(item))


def sign(store, key, **values):
    """As if the published article had been approved on these terms from the start."""
    row = store.get("NEWS", key)
    row["approval"].update(values)
    row["seal"] = article_seal(row)
    save(store, row)
    issue = store.get("ISSUE", row["listed"])
    issue["seals"][row["rank"] - 1] = row["seal"]
    change(store, "ISSUE", row["listed"], seals=issue["seals"])


def rename_run(isolated):
    """The next run on the same ledger. No operation starts one yet."""
    change(isolated[0], *CURRENT, run_id=NEXT)


def test_an_approval_is_signed_for_this_target_only(isolated, ready):
    base, clock = isolated
    decide(isolated)
    row = news(isolated)
    assert row["approval"] == dict(
        target=TARGET,
        first=str(DUE_DAY),
        last=str(DUE_DAY + timedelta(days=2)),  # The last morning within 72 hours.
        at=millis(NOW),
        until=millis(END),
    )
    assert row["approved_at"] == millis(minute(DUE_DAY, 0))  # Business time, as before.
    assert is_approved(row)
    (log,) = [r for k, r in table(base).items() if "DECISION#" + A in k[0]]
    assert (log["approval"], log["real_at"]) == (row["approval"], millis(NOW))
    with pytest.raises(Hold, match="REVISION_MISMATCH"):  # Still valid: no second approval.
        decide(isolated)
    # Neither a pause, nor a resume, nor a later business time changes the run or the approval.
    for on in (False, True):
        manual.switch(base, clock, "owner", RUN, enabled=on)
    issue = publish(isolated)
    assert (issue["ids"], issue["target"], issue["pending"]) == ([A], TARGET, 1)
    assert desk(isolated).publish() == issue
    assert news(isolated)["published_revision"] == row["revision"] + 1  # Not the approved content.
    clock.at = END - timedelta(milliseconds=1)
    assert [i["entry_id"] for i in dispatch(isolated, "v1/news")["items"]] == [A]


@pytest.mark.parametrize(
    "field, value",
    [
        ("target", dict(TARGET, run=NEXT)),
        ("target", dict(TARGET, ledger=NEXT)),
        ("target", dict(TARGET, readers="readers")),
        ("target", None),
        ("first", str(NEXT_DAY)),
        ("last", str(DUE_DAY - timedelta(days=1))),
        ("at", millis(NOW) + 1),
        ("until", millis(NOW)),
        *[(key, bad) for key in ("first", "last", "at", "until") for bad in (None, "")],
        (None, {}),
        (None, "x"),
    ],
)
def test_any_other_approval_is_not_used(isolated, ready, field, value):
    """Signed correctly, so the content still matches. The other article is published anyway."""
    for key in (A, B):
        decide(isolated, key=key)
    store = desk(isolated).store
    row = store.get("NEWS", A)
    assert applies(row, TARGET, str(DUE_DAY), millis(NOW))
    row["approval"] = value if field is None else dict(row["approval"], **{field: value})
    row["seal"] = article_seal(row)
    store.commit(row)
    assert is_approved(news(isolated))
    shown = {i["id"]: i for i in dispatch(isolated, "admin/desk")["articles"]}
    later = str(NEXT_DAY) if field == "first" and value else None
    assert shown[A]["publication_day"] == later and shown[B]["publication_day"] == str(DUE_DAY)
    issue = publish(isolated)
    assert (issue["ids"], issue["pending"]) == ([B], 1)
    counts = issue["publication_snapshot"]
    assert counts["approved_at_cutoff"] == counts["publishable_at_release"] == 1
    decide(isolated, "hide")  # Taking it down never needs a usable approval.
    assert news(isolated)["state"] == "HIDDEN"


def test_an_approval_from_before_the_pin_and_one_from_after_it(isolated, monkeypatch):
    prepare(isolated, monkeypatch, pinned=False)
    for key in (A, B):
        decide(isolated, key=key)
    old = news(isolated)
    assert "approval" not in old
    pin(isolated, monkeypatch, current(isolated))
    shown = dispatch(isolated, "admin/desk")["articles"]
    assert [i["publication_day"] for i in shown] == [None, None]
    store = desk(isolated).store
    new = store.get("NEWS", B)
    new["approval"] = dict(
        target=TARGET, first=str(DUE_DAY), last=str(DUE_DAY), at=millis(NOW), until=millis(END)
    )
    new["seal"] = article_seal(new)
    store.commit(new)
    at = minute(DUE_DAY, 7, 5)
    legacy, _ = prepare_issue([old, new], {}, at, old["grant"])
    assert legacy["ids"] == [A] and "target" not in legacy  # The old path refuses the new one.
    assert publish(isolated)["ids"] == [B]


@pytest.mark.parametrize("late", [False, True])
def test_the_real_end_passes_while_the_business_clock_stands_still(isolated, monkeypatch, late):
    soon = NOW + timedelta(hours=1)
    prepare(isolated, monkeypatch, ends=(soon, END))
    for key in (A, B):
        decide(isolated, key=key)
    assert news(isolated)["approval"]["until"] == millis(soon)
    move(isolated, 7, 5)
    if late:  # Between the selection and the write.
        select = desk_module.prepare_issue

        def then_end(*args, **kwargs):
            result = select(*args, **kwargs)
            isolated[1].at = soon
            return result

        monkeypatch.setattr(desk_module, "prepare_issue", then_end)
    else:
        isolated[1].at = soon
    assert desk(isolated).publish()["ids"] == [B]
    isolated[1].at = soon - timedelta(hours=1)
    assert news(isolated)["state"] == "APPROVED"


def test_nothing_is_approved_after_its_real_end(isolated, monkeypatch):
    soon = NOW + timedelta(hours=1)
    prepare(isolated, monkeypatch, ends=(soon, END))
    version = news(isolated)["revision"]
    isolated[1].at = soon
    with pytest.raises(Hold):
        decide(isolated, version=version)
    isolated[1].at = NOW
    # Some ends are read nowhere else, such as the permission to publish from a full text.
    monkeypatch.setattr(releases, "publication_end", lambda *a: millis(NOW))
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        decide(isolated)
    assert news(isolated)["state"] == "READY"


def test_a_missing_end_is_refused_and_never_filled_in():
    binding = dict(
        until=None,
        discovery_plan=dict(until=None),
        fulltext_grants={A: dict(store=70_000, publish=60_000)},
        record_grants=dict(r=dict(until=50_000)),
    )
    permit = SimpleNamespace(until=None)
    rights = dict(until=90_000, event=A, document="d", record_grant="r")

    def end(row=None, drop=(), **scope):
        source = {k: v for k, v in rights.items() if k not in drop}
        row = row or dict(retention_until=80, release=dict(rights=source))
        return releases.publication_end(row, dict(binding, **scope), permit)

    assert end() == 50_000
    assert end(drop=["record_grant"]) == 60_000
    assert end(drop=["record_grant", "document"]) == 80_000
    assert end(dict(retention_until=80)) == 80_000  # A paper has no rights of its own.
    assert end(until=40_000) == end(discovery_plan=dict(until=40_000)) == 40_000
    for missing in (
        lambda: end(dict(release=dict(rights=rights))),
        lambda: end(dict(retention_until=None)),
        lambda: end(drop=["until"]),
        lambda: end(dict(retention_until=80, release=dict(rights=dict(rights, until=None)))),
        lambda: end(fulltext_grants={}),
        lambda: end(fulltext_grants={A: dict(store=70_000)}),
        lambda: end(fulltext_grants={A: dict(store=70_000, publish=None)}),
        lambda: end(record_grants=dict(r={})),
    ):
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            missing()


@pytest.mark.parametrize("approved", [False, True])
@pytest.mark.parametrize("case", ["rights", "version", "grants", "source", "plan", "no_end"])
def test_a_changed_source_permission_is_never_replaced(isolated, ready, approved, case):
    """Both the approval and the publication read the current permission of every source again."""
    for key in (A, B) if approved else (B,):
        decide(isolated, key=key)
    store = desk(isolated).store
    row, setup = store.get("NEWS", A), store.get("SETUP", "READY")
    rights = row["release"]["rights"]
    if case in ("rights", "no_end"):
        # The owner permits it again, on other terms. The draft was made under the old ones.
        rights.update(dict(until=None) if case == "no_end" else dict(basis="https://example.org/b"))
        setup["release_grants"][rights["approval"]] = digest(encoded(rights))
    elif case == "version":
        row["release"]["version"] = "v2"
    elif case == "grants":
        setup["release_grants"][rights["approval"]] = digest(encoded(dict(rights, basis="other")))
    elif case == "source":
        setup["primary_approvals"].remove(rights["approval"])
    else:
        rights["plan"] = "0" * 64
        setup["release_grants"][rights["approval"]] = digest(encoded(rights))
    store.commit(setup)
    save(store, row)
    before = news(isolated)
    if not approved:
        with pytest.raises(Hold):
            decide(isolated)
        assert news(isolated) == before
    assert publish(isolated)["ids"] == [B]


def test_the_issues_follow_the_business_clock(isolated, ready):
    """After the cutoff, only an article allowed to be carried over waits for the next issue."""
    store = desk(isolated).store
    row = store.get("NEWS", B)
    rights = row["release"]["rights"]
    row["carry_until"] = rights["carry_until"] = row["review_until"] + 86400
    row["proof_binding"] = proof_binding(row)
    setup = store.get("SETUP", "READY")
    setup["release_grants"][rights["approval"]] = digest(encoded(rights))
    store.commit(row, setup)
    move(isolated, 6, 46)
    with pytest.raises(Hold, match="WINDOW_CLOSED"):
        decide(isolated)
    assert news(isolated)["state"] == "READY"
    decide(isolated, key=B)
    given = news(isolated, B)["approval"]
    assert given["first"] == given["last"] == str(NEXT_DAY)
    assert publish(isolated)["ids"] == []
    assert publish(isolated, NEXT_DAY)["ids"] == [B]


def test_a_final_day_is_not_opened_again(isolated, ready):
    store = desk(isolated).store
    grant = news(isolated)["grant"]
    first = dict(pk="ISSUE", sk=str(DUE_DAY), grant=grant, ids=[], seals=[], at=1, pending=0)
    store.commit(first)
    decide(isolated)  # The next issue, which its rights and its age still allow.
    assert news(isolated)["approval"]["first"] == str(NEXT_DAY)
    store.commit(dict(first, sk=str(NEXT_DAY), revision=0))
    with pytest.raises(Hold, match="WINDOW_CLOSED"):
        decide(isolated, key=B)
    saved = table(isolated[0])
    with pytest.raises(Hold, match="STORE_CONFLICT"):  # No target is not this target.
        publish(isolated)
    assert news(isolated)["state"] == "APPROVED"
    assert {k: v for k, v in table(isolated[0]).items() if k != CURRENT} == {
        k: v for k, v in saved.items() if k != CURRENT
    }


def test_another_run_never_receives_the_same_days_success(isolated, ready):
    for key in (A, B):
        decide(isolated, key=key)
    move(isolated, 7, 5)
    rename_run(isolated)
    for item in dispatch(isolated, "admin/desk")["articles"]:
        assert item["publication_day"] is None
    store, sim, permit = shared_run.session(current(isolated))
    issue, changes = prepare_issue(
        list(store.query("NEWS", "")),
        {},
        sim.now(),
        permit.grant,
        target=store.target,
        real_at=millis(NOW),
    )
    assert (issue["ids"], changes, issue["pending"]) == ([], [], 2)
    change(isolated[0], *CURRENT, run_id=RUN)
    assert desk(isolated).publish()["ids"]
    move(isolated, 7, 15)
    assert jobs._monitor(desk(isolated))["published"] == 2
    rename_run(isolated)
    with pytest.raises(Hold, match="STORE_CONFLICT"):
        desk(isolated).publish()
    with pytest.raises(Hold, match="STORE_CONFLICT"):
        jobs._monitor(desk(isolated))
    # What the owner could already read stays, whoever published it.
    assert len(dispatch(isolated, "v1/news")["items"]) == 2


def test_the_days_check_counts_only_this_targets_issue(isolated, ready):
    decide(isolated)
    publish(isolated)
    move(isolated, 7, 15)
    rename_run(isolated)
    result = jobs._monitor(desk(isolated))
    assert (result["reason"], result["target"]) == ("MISSING_ISSUE", dict(TARGET, run=NEXT))


def test_the_row_and_the_server_must_name_the_same_ledger(isolated, ready):
    run = current(isolated)
    for ledger in (None, NEXT):
        run.marker = dict(run.marker, ledger_id=ledger)
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            _ = run.target


def test_moving_on_never_accepts_another_runs_issue(isolated, ready, monkeypatch):
    store = desk(isolated).store
    grant = news(isolated)["grant"]
    other = dict(TARGET, run=NEXT)
    store.commit(dict(pk="ISSUE", sk=str(NEXT_DAY), grant=grant, ids=[], seals=[], target=other))
    monkeypatch.setattr(shared_run, "_dispatch", lambda *a: dict(state="NO_PUBLICATION"))
    with pytest.raises(ApiError, match="UNAVAILABLE"):
        shared_run.advance(current(isolated), NEXT_DAY)
    change(store, "ISSUE", str(NEXT_DAY), target=TARGET)
    shared_run.advance(current(isolated), NEXT_DAY)
    assert current(isolated).day == NEXT_DAY


@pytest.mark.parametrize("case", ["hide", "pause", "grant", "run"])
def test_a_withdrawal_and_a_publication_never_both_win(isolated, ready, monkeypatch, case):
    base, clock = isolated
    for key in (A, B):
        decide(isolated, key=key)
    move(isolated, 7, 5)
    target = desk(isolated)
    version = news(isolated)["revision"]
    select = desk_module.prepare_issue

    def withdraw_first(*args, **kwargs):
        monkeypatch.setattr(desk_module, "prepare_issue", select)
        result = select(*args, **kwargs)
        write = type(target.store)._transact

        def late(self, actions):
            monkeypatch.setattr(type(target.store), "_transact", write)
            if case == "hide":
                decide(isolated, "hide")
            elif case == "pause":
                manual.switch(base, clock, "owner", RUN, enabled=False)
            elif case == "grant":
                change(desk(isolated).store, "SETUP", "READY", primary_approvals=[])
            else:
                rename_run(isolated)
            write(self, actions)

        monkeypatch.setattr(type(target.store), "_transact", late)
        return result

    monkeypatch.setattr(desk_module, "prepare_issue", withdraw_first)
    with pytest.raises(Conflict):
        target.publish()
    rows = table(base)
    states = {k[1]: r["state"] for k, r in rows.items() if k[0].endswith("#NEWS")}
    assert states == {A: "HIDDEN" if case == "hide" else "APPROVED", B: "APPROVED"}
    assert not [k for k in rows if k[0].endswith("#ISSUE")]
    if case == "hide":
        assert desk(isolated).publish()["ids"] == [B]
        with pytest.raises(Hold, match="REVISION_MISMATCH"):
            decide(isolated, "hide", B, version)  # The publication won this one.


def test_a_question_joins_only_its_articles_target(isolated, ready):
    for key in (A, B):
        decide(isolated, key=key)
    publish(isolated)
    store = desk(isolated).store
    sign(store, A, last=str(DUE_DAY))  # The question has its own days.
    sign(store, B)
    shown = {i["id"]: i for i in dispatch(isolated, "admin/desk")["articles"]}
    assert shown[A].get("can_schedule_question") and shown[B].get("can_schedule_question")
    sign(store, B, target=dict(TARGET, run=NEXT))
    shown = {i["id"]: i for i in dispatch(isolated, "admin/desk")["articles"]}
    assert shown[A].get("can_schedule_question") and "can_schedule_question" not in shown[B]
    before = news(isolated, B)
    with pytest.raises(Hold, match="WINDOW_CLOSED"):
        decide(isolated, "approve_question", B)
    assert news(isolated, B) == before
    decide(isolated, "approve_question")
    day = str(NEXT_DAY)
    given = news(isolated)["question_approval"]["approval"]
    assert given == dict(target=TARGET, first=day, last=day, at=millis(NOW), until=millis(END))
    forged = deepcopy(news(isolated))
    forged["question_approval"]["approval"]["until"] += 1
    assert approved_attachment(news(isolated)) and not approved_attachment(forged)
    scheduled = {i["id"]: i for i in dispatch(isolated, "admin/desk")["articles"]}[A]
    assert scheduled["question_scheduled_for"] == day

    rename_run(isolated)
    assert not any(
        "question_scheduled_for" in i for i in dispatch(isolated, "admin/desk")["articles"]
    )
    move(isolated, 7, 0, NEXT_DAY)
    store, sim, permit = shared_run.session(current(isolated))
    args = ([store.get("NEWS", A)], {}, sim.now(), permit.grant)
    issue, changes = prepare_issue(*args, target=store.target, real_at=millis(NOW))
    assert not changes and "question_updates" not in issue
    change(isolated[0], *CURRENT, run_id=RUN)
    for real_at, active in ((millis(END), False), (millis(NOW), True)):
        _, changes = prepare_issue(*args, target=TARGET, real_at=real_at)
        assert bool(changes) is active
    issue = desk(isolated).publish()
    assert (issue["ids"], issue["question_updates"]) == ([], [A])
    row = news(isolated)
    assert row["question_approval"]["approval"] == given and row["listed"] == str(DUE_DAY)
    rename_run(isolated)  # Reading depends on neither the run nor the end of the approval.
    assert dispatch(isolated, "v1/news/" + A)["question"]
    assert "question" not in dispatch(isolated, "v1/news/" + B)


def test_a_question_needs_an_open_issue(isolated, ready):
    decide(isolated)
    grant = publish(isolated)["grant"]
    later = dict(pk="ISSUE", sk=str(NEXT_DAY), grant=grant, ids=[], seals=[], target=TARGET)
    desk(isolated).store.commit(later)
    shown = {i["id"]: i for i in dispatch(isolated, "admin/desk")["articles"]}
    assert "can_schedule_question" not in shown[A]
    with pytest.raises(Hold, match="WINDOW_CLOSED"):
        decide(isolated, "approve_question")


def test_a_question_is_added_to_an_approved_article_of_this_target(isolated, ready):
    decide(isolated)
    given = news(isolated)["approval"]
    rename_run(isolated)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        decide(isolated, "approve_question")
    change(isolated[0], *CURRENT, run_id=RUN)
    move(isolated, 5)
    decide(isolated, "approve_question")
    row = news(isolated)
    assert row["with_question"] and row["approval"] == given and is_approved(row)


def test_papers_and_their_edits(isolated, monkeypatch):
    """A paper ends with its storage. Editing its question keeps the article's approval."""
    isolated[1].at = NOW
    run = begin(isolated, monkeypatch)
    shared_run.move(run, minute(run.day, 18, 3))
    store, sim, _ = shared_run.session(current(isolated))
    mock_services((store, sim), monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert feed  # The fixture feed is replayed through the same transport.
    shared_run.execute(current(isolated), inputs=inputs(current(isolated)))
    run = pin(isolated, monkeypatch, current(isolated))
    (item,) = [i for i in dispatch(isolated, "admin/desk")["articles"] if i["state"] == "READY"]
    key = item["id"]
    decide(isolated, "approve_both", key)
    row = news(isolated, key)
    first, last = run.day + timedelta(days=1), run.day + timedelta(days=2)
    assert (row["approval"]["first"], row["approval"]["last"]) == (str(first), str(last))
    assert row["approval"]["until"] == row["retention_until"] * 1000
    quiz = {k: v for k, v in row["item"]["question"].items() if k != "topic"}
    edited = dict(quiz, situation=quiz["situation"] + "架空の追記です。")
    edit = dict(id=key, version=row["revision"], kind="question", changes=edited, reason="架空")
    dispatch(isolated, "admin/edit", edit)
    changed = news(isolated, key)
    assert changed["approval"] == row["approval"] and is_approved(changed)
    assert changed["state"] == "APPROVED" and not changed["with_question"]
    fields = ("title", "summary", "explanation", "focus", "discussion")
    body = {k: changed["item"][k] for k in fields if k in changed["item"]}
    body["focus"] = body["focus"] + "架空の追記です。"
    edit.update(version=changed["revision"], kind="article", changes=body)
    dispatch(isolated, "admin/edit", edit)
    checked = news(isolated, key)
    assert checked["state"] == "RECHECK"
    assert not {"approval", "seal", "approved_at"} & checked.keys()


def test_a_demo_never_holds_the_pinned_ledger(isolated, ready):
    store, sim, permit = shared_run.session(current(isolated))
    demo = Permit("demo", permit.grant, millis(END), frozenset())
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        Desk(store, sim, demo)


def test_a_damaged_row_does_not_stop_the_others(isolated, ready):
    for key in (A, B):
        decide(isolated, key=key)
    store = desk(isolated).store
    row = deepcopy(store.get("NEWS", A))
    row["approval"]["until"] += 1  # No longer what was signed.
    save(store, row)
    assert not is_approved(news(isolated))
    assert publish(isolated)["ids"] == [B]
