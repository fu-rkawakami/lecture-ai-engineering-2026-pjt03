"""An article whose grant cannot be told is set apart. None is made up, and the others go on."""

import logging
from datetime import timedelta

import pytest
from test_approval_target import A, B, decide, desk, news, prepare, publish, save
from test_daily_cycle import MORNING
from test_damaged_issue import act, again, having, items, remove, rewrite, without
from test_damaged_issue import issued as issued
from test_early_operations import isolated as isolated
from test_manual_visibility import DUE_DAY
from test_operations import call, mock_services, start, wake
from test_operations import env as env
from test_operator_quality import save as review_as
from test_release_edit import edit as edit_held
from test_release_edit import review as review

from pjt03.common.clock import millis
from pjt03.common.config import Hold
from pjt03.daily.desk import Desk, minute
from pjt03.daily.revision import edit
from pjt03.operations import runtime
from pjt03.operations.releases import revoke

OTHER = "0" * 64
UNCLEAR = [without("grant"), *[having(grant=v) for v in ("", " ", 7, True, ["x"])]]


def reports(caplog, ledger, path, user="owner"):
    caplog.clear()
    with caplog.at_level(logging.INFO):
        view = call(ledger, path, user=user)
    return view, [r.getMessage() for r in caplog.records if r.name == "pjt03.common.diagnostics"]


@pytest.mark.parametrize("damage", UNCLEAR)
def test_one_published_article_of_an_unclear_grant_stops_nothing_else(issued, caplog, damage):
    ledger, store, day, keys = issued
    user = "owner" if keys[1:] else "fictional-reader-one"
    bad, *rest = keys
    title = store.get("NEWS", bad)["item"]["title"]
    first_rev = store.get("NEWS", bad).get("published_revision")
    rewrite(store, "NEWS", bad, damage)
    if getattr(store, "target", None) is not None:
        from pjt03.adapters.dynamo import pack
        from pjt03.daily.read_model import read_news_sk, read_pk

        news_pk = read_pk(store.target["ledger"], "NEWS")
        body_sk = read_news_sk(bad, first_rev, question=False)
        read_row = store.get(news_pk, body_sk)
        store.client.put_item(TableName=store.table, Item=pack(damage(read_row) | dict(pk=news_pk)))
    row = store.get("NEWS", bad)
    for path, user_ in (("admin/desk", "owner"), ("v1/news", user)):
        view, lines = reports(caplog, ledger, path, user_)
        listed = view["articles"] if "articles" in view else view["items"]
        assert [a.get("id", a.get("entry_id")) for a in listed] == rest
        (line,) = lines
        assert bad not in line and title not in line and "example" not in line
    assert view["status"] == ("PUBLISHED" if rest else "WITHHELD")
    for action in ("hide", "approve", "reject", "approve_question", "rewrite"):
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            act(ledger, action, bad, row["revision"])
    assert store.get("NEWS", bad) == row
    for key in rest:
        act(ledger, "hide", key, store.get("NEWS", key)["revision"])
        assert store.get("NEWS", key)["state"] == "HIDDEN"


def test_an_article_of_another_grant_is_left_out_without_a_report(issued, caplog):
    ledger, store, day, keys = issued
    rewrite(store, "NEWS", keys[0], having(grant=OTHER))
    for path in ("admin/desk", "v1/news"):
        user = "owner" if path.startswith("admin") or keys[1:] else "fictional-reader-one"
        assert reports(caplog, ledger, path, user)[1] == []
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        act(ledger, "hide", keys[0], store.get("NEWS", keys[0])["revision"])


@pytest.fixture(params=["manual", "pinned", "daily"])
def waiting(request, monkeypatch):
    """One draft that may be approved now, on each route."""
    if request.param != "daily":
        ledger = request.getfixturevalue("isolated")
        prepare(ledger, monkeypatch, pinned=request.param == "pinned")
        return ledger, desk(ledger).store, A
    ledger = request.getfixturevalue("env")
    mock_services(ledger, monkeypatch)
    start(ledger)
    assert wake(ledger) == "DONE"
    (draft,) = call(ledger, "admin/desk")["articles"]
    return ledger, ledger[0], draft["id"]


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_the_right_version_is_not_enough_for_a_decision(waiting, action):
    """The very same request is accepted once the grant is there again."""
    ledger, store, key = waiting
    saved = items(store)
    for damage in UNCLEAR:
        again(store, saved)
        rewrite(store, "NEWS", key, damage)
        row = store.get("NEWS", key)
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            act(ledger, action, key, row["revision"])
        assert store.get("NEWS", key) == row
    again(store, saved)
    rewrite(store, "NEWS", key, having())
    assert store.get("NEWS", key)["revision"] == row["revision"]
    act(ledger, action, key, row["revision"])
    assert store.get("NEWS", key)["state"] == dict(approve="APPROVED", reject="REJECTED")[action]


def test_neither_a_withdrawal_nor_an_edit_goes_past_it(waiting):
    ledger, store, key = waiting
    for damage in UNCLEAR:
        rewrite(store, "NEWS", key, damage)
        row, setup = store.get("NEWS", key), store.get("SETUP", "READY")
        if "release" in row:
            with pytest.raises(Hold, match="REVISION_MISMATCH"):
                revoke(desk(ledger), key, row["revision"])
        else:
            whole = Desk(*ledger, runtime.active(store, ledger[1].now()))
            with pytest.raises(Hold, match="PERMISSION_CHANGED"):
                edit(whole, key, row["revision"], "article", {}, "架空の理由")
        assert store.get("NEWS", key) == row and store.get("SETUP", "READY") == setup


@pytest.mark.parametrize("left", [True, False])
@pytest.mark.parametrize("damage", UNCLEAR)
def test_a_morning_is_not_complete_with_a_draft_of_an_unclear_grant(
    isolated, monkeypatch, damage, left
):
    """It is neither counted nor guessed. What was approved is published all the same."""
    prepare(isolated, monkeypatch)
    store = desk(isolated).store
    if left:
        decide(isolated, key=A)
    else:
        remove(store, "NEWS", A)
    save(store, damage(store.get("NEWS", B)))
    before = store.get("NEWS", B)
    issue = publish(isolated)
    assert (issue["ids"], issue["pending"], issue["partial"]) == ([A] * left, 0, True)
    assert issue["publication_snapshot"]["approved_at_cutoff"] == issue["candidates"] == left
    assert store.get("NEWS", B) == before
    page = call(isolated, "v1/news", user="owner")
    assert (page["status"], len(page["items"])) == (("PARTIAL", 1) if left else ("FAILED", 0))
    (day,) = [
        d for d in call(isolated, "admin/desk")["insights"]["days"] if d["day"] == str(DUE_DAY)
    ]
    assert day["published"] == left
    assert left or "未完了または未確認" in day["zero_reason"]


@pytest.mark.parametrize(
    "change,partial",
    [
        ({}, True),
        *[(dict(state=v), True) for v in ("RECHECK", "REWRITE", "HELD", None, " ")],
        *[(dict(state=v), False) for v in ("REJECTED", "HIDDEN")],
        (dict(state="PUBLISHED", listed="2026-12-01", rank=1), False),
        (dict(archived_at=1), False),
        (dict(grant=OTHER), False),
        (dict(due=str(DUE_DAY + timedelta(days=1))), False),
        (dict(due=str(DUE_DAY - timedelta(days=2)), carry_until=1), False),
        (dict(published_at=millis(minute(DUE_DAY, 8))), False),
        (dict(deadline=millis(minute(DUE_DAY, 7))), False),
        (dict(retention_until=1), False),
    ],
)
def test_only_a_draft_that_could_be_news_of_today_leaves_it_open(
    isolated, monkeypatch, change, partial
):
    prepare(isolated, monkeypatch)
    store = desk(isolated).store
    remove(store, "NEWS", A)
    save(store, without("grant")(store.get("NEWS", B)) | change)
    issue = publish(isolated)
    assert (issue["ids"], issue["pending"], issue["partial"]) == ([], 0, partial)
    status = call(isolated, "v1/news", user="owner")["status"]
    assert status == ("FAILED" if partial else "EMPTY")


@pytest.mark.parametrize("damage", UNCLEAR)
def test_the_usual_morning_says_so_too(env, monkeypatch, damage):
    mock_services(env, monkeypatch)
    start(env)
    assert wake(env) == "DONE"
    store, clock = env
    (draft,) = call(env, "admin/desk")["articles"]
    rewrite(store, "NEWS", draft["id"], damage)
    before = store.get("NEWS", draft["id"])
    clock.at = MORNING
    assert wake(env) in ("NO_PUBLICATION", "CHECK_REQUIRED")
    issue = store.get("ISSUE", str(MORNING.date()))
    assert (issue["ids"], issue["pending"], issue["partial"]) == ([], 0, True)
    assert store.get("NEWS", draft["id"]) == before
    assert call(env, "v1/news", user="fictional-reader-one")["status"] == "FAILED"


def test_whoever_collects_still_needs_every_article(isolated, monkeypatch):
    prepare(isolated, monkeypatch)
    store = desk(isolated).store
    save(store, without("state")(news(isolated, A)))
    assert len(desk(isolated).rows()) == 2
    save(store, without("grant")(news(isolated, B)))
    for read in (desk(isolated).rows, desk(isolated).saved):
        with pytest.raises(KeyError, match="grant"):
            read()


def test_a_draft_that_cannot_be_told_holds_its_place(isolated, monkeypatch):
    """A limit is never passed because of it."""
    prepare(isolated, monkeypatch)
    store, day = desk(isolated).store, str(DUE_DAY)
    row = news(isolated, B)
    for change, number in [
        (having(), 2),
        (having(state="REJECTED"), 1),
        (without("state"), 2),
        (having(state=" "), 2),
        (without("grant"), 2),
        (having(grant=7), 2),
        (without("grant", "state"), 2),
        (having(grant=OTHER), 1),
        (having(archived_at=1), 1),
        (having(due=str(DUE_DAY + timedelta(days=1))), 1),
        (lambda r: without("grant")(r) | dict(state="HIDDEN"), 1),
    ]:
        save(store, change(row))
        assert desk(isolated).taken(day) == number


@pytest.mark.parametrize("lost", ["state", "grant"])
def test_a_rejected_paper_can_still_be_returned(isolated, monkeypatch, lost):
    from test_early_harvest import ir

    mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert wake(isolated) == "DONE"
    (first,) = call(isolated, "admin/desk")["articles"]
    review_as(isolated, first, "reject", human="error")
    store = isolated[0]
    row = store.get("NEWS", first["id"])
    other = without(lost, "revision")(row | dict(state="HELD", sk=OTHER)) | dict(revision=0)
    store.commit(other)
    limit, whole = [1], Desk.review_limit
    monkeypatch.setattr(Desk, "review_limit", lambda *args: limit[0] or whole(*args))
    (seen,) = call(isolated, "admin/desk")["articles"]
    assert seen["returnable"] is False
    with pytest.raises(Hold, match="DRAFT_LIMIT"):
        review_as(isolated, seen, "rewrite", human="unknown")
    limit[0] = None
    (seen,) = call(isolated, "admin/desk")["articles"]
    assert seen["returnable"] is True
    review_as(isolated, seen, "rewrite", human="unknown")
    assert store.get("NEWS", first["id"])["state"] == "REWRITE"


@pytest.mark.parametrize("lost", ["state", "grant"])
def test_a_held_product_can_still_be_edited(isolated, review, monkeypatch, lost):
    """Its list asks how many places are left for the day."""
    store, (item, *_) = isolated[0], review
    (entry,) = [e for e in store.query("CACHE", "") if e.get("draft", {}).get("state") == "HELD"]
    due = entry["draft"]["due"]
    other = dict(pk="NEWS", sk=OTHER, due=due, state="READY", grant=entry["draft"]["grant"])
    store.commit(without(lost)(other | dict(published_at=0, review_until=2**40)))
    (seen,) = call(isolated, "admin/desk")["articles"]
    assert seen["id"] == item["id"]
    edit_held(isolated, item, discussion="架空の問いを変えたらどう検討しますか？")
