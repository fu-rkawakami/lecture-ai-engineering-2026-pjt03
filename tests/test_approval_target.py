"""An approval names who it is for, its issues and its real end. Synthetic articles only."""

from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace

import pytest
from botocore.exceptions import ReadTimeoutError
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
from pjt03.daily import early, jobs, reserve
from pjt03.daily.approval import (
    APPROVAL_REVISION,
    applies,
    approved_attachment,
    article_seal,
    is_approved,
    proof_binding,
)
from pjt03.daily.desk import Desk, minute
from pjt03.daily.policy import Permit
from pjt03.daily.publication import (
    _snapshot_digest,
    _version_token,
    prepare_issue,
    publication_metrics,
)
from pjt03.daily.retention import expire
from pjt03.operations import manual, releases, shared_run
from pjt03.operations.owner_window import CURRENT
from pjt03.reader.contract import ApiError

NEXT = "c" * 32
A, B = "a" * 64, "b" * 64
TARGET = dict(ledger=RUN, run=RUN, readers="owner")
NEXT_DAY = DUE_DAY + timedelta(days=1)


def prepare(isolated, monkeypatch, *, ends=(END, END), pinned=True, with_question=False):
    """Two reviewed articles on the business day's first minute. Real time is weeks later."""
    isolated[1].at = NOW
    rows = []

    def build(setup):
        for event, end in zip((A, B), ends, strict=True):
            row = _build_release_article(
                event, grant=setup["grant"], plan=setup["discovery_plan"], state="READY"
            )
            row.update(with_question=with_question)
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
    grant, day, seals, place = issue["grant"], issue["sk"], issue["seals"], row["rank"] - 1
    old, new = (_version_token(grant, day, key, seal) for seal in (seals[place], row["seal"]))
    seals[place] = row["seal"]
    saved = {k: v for k, v in issue["publication_snapshot"].items() if k != "digest"}
    for name in ("expected", "approved"):
        saved[name] = [new if token == old else token for token in saved[name]]
    saved["digest"] = _snapshot_digest(grant, day, issue["cutoff"], saved)
    change(store, "ISSUE", day, seals=seals, publication_snapshot=saved)
    if store.target is not None:
        from pjt03.daily.read_model import read_news_sk, read_pk

        ledger_id = store.target["ledger"]
        issue_pk = read_pk(ledger_id, "ISSUE")
        news_pk = read_pk(ledger_id, "NEWS")
        read_issue = store.get(issue_pk, day)
        if read_issue:
            updated_issue = dict(read_issue, pk=issue_pk, seals=seals, publication_snapshot=saved)
            store.client.put_item(TableName=store.table, Item=pack(updated_issue))
        body_sk = read_news_sk(key, row["published_revision"], question=False)
        read_body = store.get(news_pk, body_sk)
        if read_body:
            updated_body = dict(read_body, pk=news_pk, seal=row["seal"])
            store.client.put_item(TableName=store.table, Item=pack(updated_body))
    assert publication_metrics(store.get("ISSUE", day))["publication_integrity"] == "OK"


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
    # This check stands alone. Most ends are also read elsewhere, but against the business clock.
    monkeypatch.setattr(releases, "publication_end", lambda *a, **kw: millis(NOW))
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
    allow_carry(isolated, B)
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


@pytest.mark.parametrize("before_pin", [False, True])
def test_the_days_check_counts_only_this_targets_issue(isolated, monkeypatch, before_pin):
    prepare(isolated, monkeypatch, pinned=not before_pin)
    decide(isolated)
    publish(isolated)
    move(isolated, 7, 15)
    if before_pin:
        pin(isolated, monkeypatch, current(isolated))
    else:
        rename_run(isolated)
    result = jobs._monitor(desk(isolated))
    target = dict(TARGET, run=RUN if before_pin else NEXT)
    assert (result["reason"], result["target"]) == ("MISSING_ISSUE", target)
    assert result["published"] == 0
    assert [i["entry_id"] for i in dispatch(isolated, "v1/news")["items"]] == [A]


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


def before_write(monkeypatch, action):
    """Run one other operation between the last read and the write of the next transaction."""
    write = shared_run.Scoped._transact

    def late(self, actions):
        monkeypatch.setattr(shared_run.Scoped, "_transact", write)
        action()
        write(self, actions)

    monkeypatch.setattr(shared_run.Scoped, "_transact", late)


def publisher(isolated, day=DUE_DAY):
    """The desk of a move to that morning, which publishes before it saves the new time."""
    store, sim, permit = shared_run.session(current(isolated))
    sim.at = minute(day, 7)
    return Desk(store, sim, permit)


def allow_carry(isolated, key):
    """Permit the article to wait for the issue of the following day."""
    store = desk(isolated).store
    row, setup = store.get("NEWS", key), store.get("SETUP", "READY")
    rights = row["release"]["rights"]
    row["carry_until"] = rights["carry_until"] = row["review_until"] + 86400
    row["proof_binding"] = proof_binding(row)
    setup["release_grants"][rights["approval"]] = digest(encoded(rights))
    store.commit(row, setup)


def decisions(isolated):
    return [row["action"] for key, row in table(isolated[0]).items() if "#DECISION#" in key[0]]


def set_deadline(isolated, key, at):
    store = desk(isolated).store
    row = store.get("NEWS", key)
    row["deadline"] = at
    row["proof_binding"] = proof_binding(row)
    store.commit(row)


def test_an_approval_never_names_an_issue_that_just_became_final(isolated, ready, monkeypatch):
    set_deadline(isolated, A, millis(minute(DUE_DAY, 8)))  # Only this morning can carry it.
    move(isolated, 20, day=DUE_DAY - timedelta(days=1))
    before = news(isolated)
    published = []
    before_write(monkeypatch, lambda: published.append(publisher(isolated).publish()))
    with pytest.raises(Conflict):
        decide(isolated)
    assert published[0]["ids"] == [] and news(isolated) == before and not decisions(isolated)
    with pytest.raises(Hold, match="WINDOW_CLOSED"):
        decide(isolated)
    assert news(isolated) == before and not decisions(isolated)


def test_an_approval_after_the_selection_is_not_left_out(isolated, ready, monkeypatch):
    """The other order. The publication selects again and finds the new approval."""
    decide(isolated, key=B)
    set_deadline(isolated, A, millis(minute(DUE_DAY, 8)))
    target = publisher(isolated)
    before_write(monkeypatch, lambda: decide(isolated))
    with pytest.raises(Conflict):
        target.publish()
    assert not desk(isolated).store.get("ISSUE", str(DUE_DAY))
    assert sorted(target.publish()["ids"]) == [A, B]


def test_moving_on_includes_an_approval_saved_meanwhile(isolated, ready, monkeypatch):
    """Through the scheduled job, whose slot runs only once."""
    move(isolated, 20, day=DUE_DAY - timedelta(days=1))
    select = Desk.select

    def approve_first(self, *args):
        monkeypatch.setattr(Desk, "select", select)
        result = select(self, *args)
        before_write(monkeypatch, lambda: decide(isolated))
        return result

    monkeypatch.setattr(Desk, "select", approve_first)
    shared_run.advance(current(isolated), DUE_DAY)
    assert desk(isolated).store.get("ISSUE", str(DUE_DAY))["ids"] == [A]


@pytest.mark.parametrize("action", ["approve", "approve_both"])
def test_moving_past_a_day_closes_every_issue_of_an_approval(isolated, ready, monkeypatch, action):
    """The move skips today's issue and makes tomorrow's final before it saves the time."""
    allow_carry(isolated, A)
    before, save_time, refused = news(isolated), shared_run._save, []

    def decide_first(*args):
        with pytest.raises(Conflict):
            decide(isolated, action)
        refused.append((news(isolated), decisions(isolated)))
        save_time(*args)

    monkeypatch.setattr(shared_run, "_save", decide_first)
    shared_run.advance(current(isolated), NEXT_DAY)
    store = desk(isolated).store
    assert refused == [(before, [])] and not store.get("ISSUE", str(DUE_DAY))
    assert store.get("ISSUE", str(NEXT_DAY))["ids"] == []


@pytest.mark.parametrize("action", ["approve", "approve_both", "approve_question"])
def test_moving_past_a_day_includes_a_decision_saved_before_its_issue(
    isolated, ready, monkeypatch, action
):
    allow_carry(isolated, A)
    if action == "approve_question":
        decide(isolated)
    select = Desk.select

    def decide_first(self, *args):
        monkeypatch.setattr(Desk, "select", select)
        result = select(self, *args)
        before_write(monkeypatch, lambda: decide(isolated, action))
        return result

    monkeypatch.setattr(Desk, "select", decide_first)
    shared_run.advance(current(isolated), NEXT_DAY)
    assert desk(isolated).store.get("ISSUE", str(NEXT_DAY))["ids"] == [A]
    row = news(isolated)
    assert (row["approval"]["first"], row["approval"]["last"]) == (str(DUE_DAY), str(NEXT_DAY))
    assert row["with_question"] is (action != "approve")


@pytest.mark.parametrize("final", [0, 1, 2])
def test_a_question_joins_an_approval_only_while_all_its_issues_are_open(
    isolated, ready, monkeypatch, final
):
    """Only the days that the article can still reach count, whatever its record says."""
    decide(isolated)
    store = desk(isolated).store
    row = store.get("NEWS", A)
    row["approval"]["last"] = str(NEXT_DAY) if final == 2 else "9999-12-31"
    row["seal"] = article_seal(row)
    store.commit(row)
    day = str(DUE_DAY + timedelta(days=final))
    empty = dict(pk="ISSUE", sk=day, grant=row["grant"], ids=[], seals=[], target=TARGET)
    checked = []

    def finish():
        store.commit(empty)

    before_write(monkeypatch, finish)
    write = store.client.transact_write_items
    monkeypatch.setattr(
        store.client,
        "transact_write_items",
        lambda **kw: checked.append(kw["TransactItems"]) or write(**kw),
    )
    if final == 2:  # Beyond the approval, so it does not matter.
        decide(isolated, "approve_question")
        assert news(isolated)["with_question"]
    else:
        with pytest.raises(Conflict):
            decide(isolated, "approve_question")
        assert news(isolated) == row and decisions(isolated) == ["approve"]
    keys = [item["ConditionCheck"]["Key"] for item in checked[-1] if "ConditionCheck" in item]
    days = [key["sk"]["S"] for key in keys if key["pk"]["S"].endswith("#ISSUE")]
    assert days == [str(DUE_DAY + timedelta(days=n)) for n in range(2 if final == 2 else 3)]


@pytest.mark.parametrize("case", ["later", "target", "ended", "damaged"])
def test_no_decision_makes_an_unselected_approval_fit_the_issue(isolated, ready, monkeypatch, case):
    """Whether or not the publication selects again, it never carries this article."""
    decide(isolated)
    store = desk(isolated).store
    row = store.get("NEWS", A)
    changed = dict(
        later=dict(first=str(NEXT_DAY)),
        target=dict(target=dict(TARGET, run=NEXT)),
        ended=dict(until=millis(NOW)),
        damaged=dict(until=millis(END) + 1),
    )[case]
    row["approval"].update(changed)
    if case != "damaged":
        row["seal"] = article_seal(row)
    store.commit(row)
    target = publisher(isolated)
    outcome = []

    def add_question():
        try:
            decide(isolated, "approve_question")
            outcome.append("saved")
        except Hold as exc:
            outcome.append(exc.reason)

    before_write(monkeypatch, add_question)
    if case == "later":  # Any saved approval asks for a new selection, which finds the same.
        with pytest.raises(Conflict):
            target.publish()
    assert target.publish()["ids"] == []
    after = news(isolated)
    assert after["approval"] == row["approval"] and after["state"] == "APPROVED"
    expected = dict(later="saved", damaged="NO_QUESTION").get(case, "PERMISSION_CHANGED")
    assert outcome == [expected]
    if case == "later":  # Its own issue still carries both parts.
        assert publisher(isolated, NEXT_DAY).publish()["ids"] == [A]
        assert news(isolated)["with_question"]


def counter(isolated):
    return desk(isolated).store.get(*APPROVAL_REVISION).get("revision", 0)


def between(monkeypatch, *actions):
    """Run one action after each of the next selections, just before that issue is saved."""
    select, waiting = Desk.select, list(actions)

    def select_then_act(self, *args):
        result = select(self, *args)
        if waiting:
            before_write(monkeypatch, waiting.pop(0))
        return result

    monkeypatch.setattr(Desk, "select", select_then_act)


@pytest.mark.parametrize("approved_before", [False, True])
@pytest.mark.parametrize("case", ["rechecked", "new"])
def test_an_article_that_only_now_became_ready_is_not_left_out(
    isolated, ready, monkeypatch, case, approved_before
):
    """The selection could not know the version of this article, or not even the article."""
    if approved_before:
        decide(isolated, key=B)
    move(isolated, 20, day=DUE_DAY - timedelta(days=1))
    store = desk(isolated).store
    row = store.get("NEWS", A)
    if case == "rechecked":
        store.commit(dict(row, state="RECHECK"))
    else:
        store.client.delete_item(TableName=store.table, Key=store.key("NEWS", A))

    def finish_and_approve():
        saved = news(isolated)
        desk(isolated).store.commit(dict(row, revision=saved.get("revision", 0)))
        decide(isolated)

    between(monkeypatch, finish_and_approve)
    assert counter(isolated) == approved_before
    shared_run.advance(current(isolated), DUE_DAY)
    issue = desk(isolated).store.get("ISSUE", str(DUE_DAY))
    assert sorted(issue["ids"]) == ([A, B] if approved_before else [A])
    assert counter(isolated) == 1 + approved_before


def test_an_approval_between_two_pages_is_not_left_out(isolated, ready, monkeypatch):
    client, pages, deciding = isolated[0].client, [], False
    query = client.query

    def one_by_one(**kwargs):
        nonlocal deciding
        if deciding or not kwargs["ExpressionAttributeValues"][":pk"]["S"].endswith("#NEWS"):
            return query(**kwargs)
        assert kwargs["ConsistentRead"] is True and "IndexName" not in kwargs
        result = query(**kwargs, Limit=1)
        pages.append([item["sk"]["S"] for item in result["Items"]])
        if len(pages) == 1:
            deciding = True
            try:
                decide(isolated)  # Its page was already read, as not approved.
            finally:
                deciding = False
        return result

    target = publisher(isolated)
    monkeypatch.setattr(client, "query", one_by_one)
    with pytest.raises(Conflict):
        target.publish()
    assert pages[:2] == [[A], [B]]
    assert target.publish()["ids"] == [A]


def test_repeated_approvals_stop_the_move_and_lose_nothing(isolated, ready, monkeypatch):
    move(isolated, 20, day=DUE_DAY - timedelta(days=1))
    between(monkeypatch, lambda: decide(isolated), lambda: decide(isolated, key=B))
    before = current(isolated).marker
    with pytest.raises(ApiError, match="UNAVAILABLE"):
        shared_run.advance(current(isolated), DUE_DAY)
    store = desk(isolated).store
    assert not store.get("ISSUE", str(DUE_DAY)) and current(isolated).marker == before
    assert {store.get("NEWS", key)["state"] for key in (A, B)} == {"APPROVED"}
    assert sorted(publisher(isolated).publish()["ids"]) == [A, B]


def test_an_interrupted_move_refuses_approvals_until_it_is_resumed(isolated, ready, monkeypatch):
    """Tomorrow's issue is final but the time was not saved. Moving again repairs that."""
    allow_carry(isolated, A)
    store = desk(isolated).store
    row, setup = store.get("NEWS", B), store.get("SETUP", "READY")
    rights = row["release"]["rights"]
    row["due"] = rights["day"] = str(NEXT_DAY)
    row["review_until"] = rights["review_until"] = row["review_until"] + 86400
    setup["release_grants"][rights["approval"]] = digest(encoded(rights))
    store.commit(row, setup)
    allow_carry(isolated, B)
    save_time = shared_run._save

    def lost(*args):
        raise Conflict

    monkeypatch.setattr(shared_run, "_save", lost)
    with pytest.raises(Conflict):
        shared_run.advance(current(isolated), NEXT_DAY)
    with pytest.raises(Conflict):
        decide(isolated)
    with pytest.raises(Hold, match="WINDOW_CLOSED"):
        decide(isolated, key=B)
    assert not decisions(isolated) and counter(isolated) == 0
    monkeypatch.setattr(shared_run, "_save", save_time)
    shared_run.advance(current(isolated), NEXT_DAY)
    decide(isolated, key=B)
    following = NEXT_DAY + timedelta(days=1)
    assert news(isolated, B)["approval"]["first"] == str(following)
    shared_run.advance(current(isolated), following)
    assert desk(isolated).store.get("ISSUE", str(following))["ids"] == [B]


def test_two_approvals_at_once_ask_the_owner_again(isolated, ready, monkeypatch):
    before_write(monkeypatch, lambda: decide(isolated, key=B))
    with pytest.raises(Conflict):
        decide(isolated)
    assert news(isolated)["state"] == "READY" and len(decisions(isolated)) == 1
    assert counter(isolated) == 1
    decide(isolated)
    assert counter(isolated) == 2


def test_an_unknown_outcome_is_read_again_and_never_sent_again(isolated, ready, monkeypatch):
    client = isolated[0].client
    write, sent = client.transact_write_items, []

    def lose_reply(**kwargs):
        sent.append(write(**kwargs))
        raise ReadTimeoutError(endpoint_url="https://example.org")

    version, target = news(isolated)["revision"], publisher(isolated)
    monkeypatch.setattr(client, "transact_write_items", lose_reply)
    with pytest.raises(ReadTimeoutError):
        decide(isolated)
    assert len(sent) == 1 and news(isolated)["state"] == "APPROVED"
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        decide(isolated, version=version)
    assert len(sent) == counter(isolated) == 1
    with pytest.raises(ReadTimeoutError):
        target.publish()
    assert target.publish()["ids"] == [A] and len(sent) == 2


def test_an_unreadable_count_is_not_a_missing_one(isolated, ready, monkeypatch):
    target = publisher(isolated)
    get = target.store.client.get_item

    def fail(**kwargs):
        if kwargs["Key"]["sk"]["S"] == APPROVAL_REVISION[1]:
            raise ReadTimeoutError(endpoint_url="https://example.org")
        return get(**kwargs)

    monkeypatch.setattr(target.store.client, "get_item", fail)
    with pytest.raises(ReadTimeoutError):
        target.publish()
    with pytest.raises(ReadTimeoutError):
        decide(isolated)
    monkeypatch.setattr(target.store.client, "get_item", get)
    assert news(isolated)["state"] == "READY"
    decide(isolated)
    damaged = dict(pk=target.store.partition("DECISION"), sk=APPROVAL_REVISION[1])
    target.store.client.put_item(TableName=target.store.table, Item=pack(damaged))
    with pytest.raises(Conflict):
        target.publish()
    with pytest.raises(Conflict):
        decide(isolated, key=B)
    assert not desk(isolated).store.get("ISSUE", str(DUE_DAY))


def test_the_count_has_no_content_and_no_end(isolated, ready):
    """Only approvals advance it. Cleaning up after the last end keeps it."""
    decide(isolated)
    decide(isolated, "approve_question")
    decide(isolated, "hide")
    decide(isolated, "reject", B)
    key = desk(isolated).store.partition("DECISION"), APPROVAL_REVISION[1]
    assert table(isolated[0])[key] == dict(pk=key[0], sk=key[1], revision=2)
    store = desk(isolated).store
    for revoke in (False, True):
        expire(store, minute(DUE_DAY + timedelta(days=60), 7), revoke=revoke)
        assert table(isolated[0])[key]["revision"] == 2


def test_an_unpinned_ledger_never_reads_or_writes_the_count(isolated, monkeypatch):
    prepare(isolated, monkeypatch, pinned=False)
    client, seen = isolated[0].client, []
    call = type(client)._make_api_call

    def record(self, name, params):
        seen.append(repr(params))
        return call(self, name, params)

    monkeypatch.setattr(type(client), "_make_api_call", record)
    decide(isolated)
    decide(isolated, "approve_question")
    decide(isolated, "approve", B)
    publish(isolated)
    decide(isolated, "approve_question", B)
    assert len(seen) > 20 and not [item for item in seen if APPROVAL_REVISION[1] in item]


@pytest.mark.parametrize("published_first", [True, False])
def test_a_question_and_its_issue_never_miss_each_other(
    isolated, ready, monkeypatch, published_first
):
    decide(isolated)
    publish(isolated)
    target = publisher(isolated, NEXT_DAY)
    if published_first:
        before = news(isolated)
        before_write(monkeypatch, lambda: target.publish())
        with pytest.raises(Conflict):
            decide(isolated, "approve_question")
        assert news(isolated) == before and decisions(isolated) == ["approve"]
    else:
        before_write(monkeypatch, lambda: decide(isolated, "approve_question"))
        with pytest.raises(Conflict):
            target.publish()
        assert target.publish()["question_updates"] == [A]


def test_a_question_for_an_approved_article_needs_an_issue_to_come(isolated, ready, monkeypatch):
    """The article missed its only issue, so neither part can be published any more."""
    set_deadline(isolated, A, millis(minute(DUE_DAY, 8)))
    decide(isolated)
    before = news(isolated)
    empty = dict(pk="ISSUE", sk=str(DUE_DAY), grant=before["grant"], ids=[], seals=[])
    store = desk(isolated).store
    before_write(monkeypatch, lambda: store.commit(dict(empty, target=TARGET)))
    with pytest.raises(Conflict):
        decide(isolated, "approve_question")
    with pytest.raises(Hold, match="WINDOW_CLOSED"):
        decide(isolated, "approve_question")
    assert news(isolated) == before and decisions(isolated) == ["approve"]


def test_every_preview_ranks_only_what_this_target_can_publish(isolated, ready, monkeypatch):
    """With a limit, the previews and the issue share one rule."""
    for key in (A, B):
        decide(isolated, key=key)
    store = desk(isolated).store
    row = store.get("NEWS", A)
    row["approval"]["target"] = dict(TARGET, run=NEXT)
    row["seal"] = article_seal(row)
    store.commit(row)
    monkeypatch.setattr(Desk, "publication_limit", lambda self, day: 1)
    target = desk(isolated)
    items = [dict(id=key, state="APPROVED", date=str(DUE_DAY), fact_replay=True) for key in (A, B)]
    target._replay_slots(target.rows(), items)
    assert "rank" not in items[0].get("slots", {})
    assert items[1]["slots"] == dict(day=str(DUE_DAY), limit=1, approved=1, rank=1)

    # A spare is suggested only while something else can fill the issue.
    spare = dict(row, sk="d" * 64, state="READY")
    monkeypatch.setattr(early, "carry_limit", lambda *a: 1)
    monkeypatch.setattr(early, "carry_deadline", lambda r: r["sk"] == spare["sk"])
    monkeypatch.setattr(reserve, "_can_extend", lambda *a: True)
    spare.update(carry_until=1, proof_binding=proof_binding(spare))
    for other, suggested in ((A, False), (B, True)):
        rows = [target.store.get("NEWS", other), spare]
        shown = [dict(id=r["sk"]) for r in rows]
        reserve.suggest_reserve(target, rows, shown)
        assert ("reserve_suggestion" in shown[1]) is suggested
    assert publish(isolated)["ids"] == [B]


def test_no_question_joins_an_issue_whose_record_names_another_version(isolated, ready):
    """The article and its place in the issue agree. Only the signed record is of before."""
    decide(isolated)
    publish(isolated)
    store, day = desk(isolated).store, str(DUE_DAY)
    record = store.get("ISSUE", day)["publication_snapshot"]

    def offered():
        (shown,) = [i for i in dispatch(isolated, "admin/desk")["articles"] if i["id"] == A]
        return shown.get("can_schedule_question", False)

    sign(store, A, last=day)
    assert offered()
    change(store, "ISSUE", day, publication_snapshot=record)
    issue = store.get("ISSUE", day)
    assert publication_metrics(issue)["publication_integrity"] == "UNAPPROVED"
    before = news(isolated)
    assert issue["seals"] == [before["seal"]] and not offered()
    with pytest.raises(Hold, match="WINDOW_CLOSED"):
        decide(isolated, "approve_question")
    assert news(isolated) == before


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
