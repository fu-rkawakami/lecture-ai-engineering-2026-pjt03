"""An answer is returned only while its article, its permission and its receipt still hold."""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
import test_operations
from botocore.exceptions import ReadTimeoutError
from manual_case import RUN
from test_approval_target import A, B, decide, desk, prepare, publish
from test_current_counts import withdraw_source
from test_daily_cycle import MORNING
from test_early_operations import isolated as isolated
from test_interests import ONE, TWO
from test_ledger_pin import change
from test_manual_visibility import END, NOW
from test_operations import call, mock_services, start, wake
from test_operations import env as env
from test_owner_products import BASE, ITEM, seed

from pjt03.adapters.dynamo import Conflict, Store, pack
from pjt03.adapters.dynamo import test_client as fixture_client
from pjt03.common.config import LOCAL_ENDPOINT, Hold, OperationsLedger
from pjt03.daily import early
from pjt03.daily.desk import Desk
from pjt03.operations import manual, products, trial
from pjt03.reader.contract import ApiError
from pjt03.reader.service import Reader

ENDED = "OPERATION_EXPIRED"


@pytest.fixture(params=["manual", "pinned", "daily"])
def opened(request, monkeypatch):
    """One published question, opened by a reader in each ledger that readers are served from."""
    if request.param == "daily":
        ledger = request.getfixturevalue("env")
        mock_services(ledger, monkeypatch)
        start(ledger)
        assert wake(ledger) == "DONE"
        (draft,) = call(ledger, "admin/desk")["articles"]
        body = dict(id=draft["id"], version=draft["version"], action="approve_both", reason="確認")
        body.update(confirmed=True, confirmed_article_format="legacy")
        call(ledger, "admin/decision", body)
        ledger[1].at = MORNING
        assert wake(ledger) == "PUBLISHED"
        return Opened(ledger, draft["id"], ONE, ledger[0])
    ledger = request.getfixturevalue("isolated")
    prepare(ledger, monkeypatch, pinned=request.param == "pinned", with_question=True)
    for key in (A, B):
        decide(ledger, "approve_both", key)
    assert publish(ledger)["ids"] == [A, B]
    return Opened(ledger, A, "owner", desk(ledger).store)


class Opened:
    def __init__(self, ledger, key, user, store):
        self.ledger, self.key, self.user, self.store = ledger, key, user, store
        self.clock = ledger[1]
        self.manual = store.settings.purpose == "early"
        self.body, self.path = self.open()

    def open(self, user=None):
        detail = call(self.ledger, "v1/news/" + self.key, user=user or self.user)
        body = dict(
            entry_id=self.key,
            entry_version=detail["article"]["entry_version"],
            question_version=detail["question"]["question_version"],
            operation_id=detail["operation"]["operation_id"],
            choice=0,
            reason=1,
        )
        return body, "v1/practice/" + detail["question"]["question_id"] + "/answers"

    def answer(self, *, user=None, **changes):
        return call(self.ledger, self.path, dict(self.body, **changes), user=user or self.user)

    def refused(self, **changes):
        """The status and code of a refusal. No part of the solution may come with it."""
        with pytest.raises(ApiError) as exc:
            self.answer(**changes)
        return exc.value.status, exc.value.code

    def total(self):
        return sum(r.get("answers", 0) for r in self.store.query("STATS", ""))

    def used(self):
        return [bool(r.get("used")) for r in self.store.query("OP", "")]

    def article(self):
        return self.store.get("NEWS", self.key)

    def withdraw(self):
        if self.manual:
            decide(self.ledger, "hide")
        else:
            self.store.commit(dict(self.article(), state="HIDDEN"))

    def revoke(self):
        """The permission of this article's source alone. The ledger's own grant still stands."""
        if self.manual:
            withdraw_source(self.ledger)
        else:
            self.store.commit(dict(self.article(), grant="0" * 64))


def before_transaction(opened, monkeypatch, action, *, times=1):
    """Act as another process, after the grading and the last read but before the check."""
    client, waiting = opened.store.client, [action] * times
    write = client.transact_write_items

    def late(**kwargs):
        if waiting:
            act = waiting.pop()
            with monkeypatch.context() as patch:
                patch.setattr(client, "transact_write_items", write)
                act()
        return write(**kwargs)

    monkeypatch.setattr(client, "transact_write_items", late)
    return waiting


def after_grading(monkeypatch, action):
    grade = Reader.answer

    def late(self, *args):
        result = grade(self, *args)
        monkeypatch.setattr(Reader, "answer", grade)
        action()
        return result

    monkeypatch.setattr(Reader, "answer", late)


@pytest.mark.parametrize("moment", ["graded", "writing"])
@pytest.mark.parametrize("used", [False, True])
@pytest.mark.parametrize("change", ["withdraw", "revoke"])
def test_an_article_closed_while_it_was_graded_is_never_answered(
    opened, monkeypatch, change, used, moment
):
    if used:
        assert not opened.answer()["already_counted"]
    act = getattr(opened, change)
    if moment == "graded":
        after_grading(monkeypatch, act)
    else:
        before_transaction(opened, monkeypatch, act)
    assert opened.refused(reason=2) == (404, "UNAVAILABLE")
    assert (opened.total(), opened.used()) == (int(used), [used])
    assert opened.refused() == (404, "UNAVAILABLE")


@pytest.mark.parametrize("read", [1, 2])
@pytest.mark.parametrize("used", [False, True])
@pytest.mark.parametrize("change", ["withdraw", "revoke"])
def test_a_later_revision_is_never_the_condition(opened, monkeypatch, change, used, read):
    """It closes right after a read of the article, before anything else can be read again."""
    if used:
        opened.answer()
    public, reads = Desk.publication, []

    def then_close(self, key):
        result = public(self, key)
        reads.append(1)
        if len(reads) == read:
            getattr(opened, change)()
        return result

    monkeypatch.setattr(Desk, "publication", then_close)
    assert opened.refused() == (404, "UNAVAILABLE")
    assert len(reads) >= read and (opened.total(), opened.used()) == (int(used), [used])


@pytest.mark.parametrize("used", [False, True])
@pytest.mark.parametrize("hidden", [False, True])
@pytest.mark.parametrize("late", [0, 1])
def test_a_receipt_that_ends_while_it_is_graded_is_not_used(
    opened, monkeypatch, hidden, used, late
):
    issued = opened.clock.at
    if used:
        opened.answer()

    def end():
        opened.clock.at = issued + timedelta(minutes=15, seconds=late)
        if hidden:
            opened.withdraw()

    after_grading(monkeypatch, end)
    expected = (404, "UNAVAILABLE") if hidden else (409, ENDED)
    assert opened.refused(reason=2) == expected
    opened.clock.at = issued
    assert (opened.total(), opened.used()) == (int(used), [used])
    opened.clock.at = issued + timedelta(minutes=15)
    assert opened.refused() == expected


def test_a_repeat_whose_receipt_ends_during_the_check_is_refused(opened, monkeypatch):
    opened.answer()
    issued = opened.clock.at

    def end():
        opened.clock.at = issued + timedelta(minutes=15)

    before_transaction(opened, monkeypatch, end)
    assert opened.refused() == (409, ENDED)


def test_the_last_moment_of_a_receipt(opened):
    opened.clock.advance(899)
    assert not opened.answer()["already_counted"]
    assert opened.answer()["already_counted"]
    assert opened.total() == 1


def test_an_unknown_receipt_is_refused_after_the_article_is_checked(opened):
    other = dict(operation_id="x" * 32)
    assert opened.refused(**other) == (409, ENDED)
    opened.withdraw()
    assert opened.refused(**other) == (404, "UNAVAILABLE")
    assert opened.total() == 0


@pytest.mark.parametrize("first", ["same", "other"])
def test_two_answers_on_one_receipt_count_once(opened, monkeypatch, first):
    """The later request is graded on its own choice, which is never stored."""
    results = []
    choice = dict(choice=0, reason=1) if first == "same" else dict(choice=2, reason=2)
    before_transaction(opened, monkeypatch, lambda: results.append(opened.answer(**choice)))
    later = opened.answer(choice=1, reason=0)
    assert (results[0]["already_counted"], later["already_counted"]) == (False, True)
    for sent, got in ((choice, results[0]), (dict(choice=1, reason=0), later)):
        assert dict(got, already_counted=True) == opened.answer(**sent)
    assert (opened.total(), opened.used()) == (1, [True])


@pytest.mark.parametrize("used", [False, True])
def test_a_change_that_keeps_the_article_public_only_repeats_the_reads(opened, monkeypatch, used):
    """A successful first answer after a race is still the first."""
    if used:
        opened.answer()

    def touch():
        """A storage-only change. The published article and its version stay as they were."""
        if opened.manual:
            change(opened.store, "SETUP", "READY", count=7)
        else:
            row = opened.article()
            row.setdefault("published_revision", row["revision"])
            opened.store.commit(row)

    waiting = before_transaction(opened, monkeypatch, touch, times=2)
    got = opened.answer(reason=2)
    assert got["already_counted"] is used and not waiting
    assert opened.total() == 1
    assert dict(got, already_counted=True) == opened.answer(reason=2)


@pytest.mark.parametrize("used", [False, True])
def test_the_third_lost_race_returns_no_result(opened, monkeypatch, used):
    if used:
        opened.answer()
    tries = []

    def busy():
        tries.append(1)
        change(opened.store, "SETUP", "READY", count=len(tries))

    before_transaction(opened, monkeypatch, busy, times=3)
    with pytest.raises(Conflict):
        opened.answer()
    assert (len(tries), opened.total(), opened.used()) == (3, int(used), [used])
    assert opened.answer()["already_counted"] is used
    assert opened.total() == 1


@pytest.mark.parametrize("saved", [False, True])
def test_a_lost_response_is_not_sent_again(opened, monkeypatch, saved):
    client, sent = opened.store.client, []
    write = client.transact_write_items

    def lost(**kwargs):
        sent.append(1)
        if saved:
            write(**kwargs)
        raise ReadTimeoutError(endpoint_url="https://dynamodb.invalid")

    with monkeypatch.context() as patch:
        patch.setattr(client, "transact_write_items", lost)
        with pytest.raises(ReadTimeoutError):
            opened.answer()
    assert (len(sent), opened.total()) == (1, int(saved))
    assert opened.answer()["already_counted"] is saved
    assert opened.total() == 1


@pytest.mark.parametrize("used", [False, True])
def test_an_answer_relies_on_the_rows_that_were_graded(opened, monkeypatch, used):
    """The stored revision, not the version on the screen, and no new kind of write."""
    opened.article()
    row = opened.article()
    row.setdefault("published_revision", row["revision"])
    opened.store.commit(row)  # The two versions now differ.
    if used:
        opened.answer()
    seen, write = [], opened.store.client.transact_write_items

    def record(**kwargs):
        seen.append(kwargs["TransactItems"])
        return write(**kwargs)

    monkeypatch.setattr(opened.store.client, "transact_write_items", record)
    opened.answer()
    (actions,) = seen
    checks = [a["ConditionCheck"] for a in actions if "ConditionCheck" in a]
    writes = [a["Put"]["Item"]["pk"]["S"].split("#")[-1] for a in actions if "Put" in a]
    assert sorted(writes) == ([] if used else ["OP", "STATS"])
    named = {c["Key"]["pk"]["S"].split("#")[-1]: c for c in checks}
    expected = {"NEWS", "SETUP"} | ({"OP"} if used else set())
    expected |= {"OWNER_SETUP"} if opened.manual else {"TRIAL"}
    assert set(named) == expected and len(checks) == len(expected) + opened.manual
    values = named["NEWS"]["ExpressionAttributeValues"]
    assert values == pack({":rev": opened.article()["revision"]})
    if not opened.manual:
        assert named["TRIAL"]["ConditionExpression"] == "attribute_not_exists(pk)"


@pytest.mark.parametrize("used", [False, True])
def test_a_stop_reaches_an_answer_in_progress(opened, monkeypatch, used):
    if used:
        opened.answer()

    def stop():
        if opened.manual:
            manual.switch(*opened.ledger, "owner", RUN, enabled=False)
        else:
            change(opened.store, "SETUP", "READY", paused=True)

    before_transaction(opened, monkeypatch, stop)
    with pytest.raises((ApiError, Hold, Conflict)):
        opened.answer()
    assert (opened.total(), opened.used()) == (int(used), [used])


@pytest.mark.parametrize("opened", ["daily"], indirect=True)
@pytest.mark.parametrize("used", [False, True])
def test_a_reader_enrolled_in_the_trial_meanwhile_is_refused(opened, monkeypatch, used):
    if used:
        opened.answer()
    enroll = dict(pk=trial.CONFIG, sk=trial._id(ONE))
    before_transaction(opened, monkeypatch, lambda: opened.store.commit(enroll))
    assert opened.refused() == (403, "FORBIDDEN")
    assert (opened.total(), opened.used()) == (int(used), [used])


@pytest.mark.parametrize("opened", ["daily"], indirect=True)
def test_only_ordinary_readers_are_counted(opened, monkeypatch):
    opened.body, opened.path = opened.open("owner")
    before_transaction(opened, monkeypatch, opened.withdraw)
    assert opened.refused(user="owner") == (404, "UNAVAILABLE")
    opened.store.commit(dict(opened.article(), state="PUBLISHED"))
    assert not opened.answer(user="owner")["already_counted"]
    assert opened.answer(user="owner")["already_counted"]
    assert opened.total() == 0
    assert opened.refused(user=TWO) == (409, ENDED)


def test_an_old_owner_feature_is_still_answered(isolated, monkeypatch):
    """These have no article row, and the reader's role may not check the row they have."""
    ref = seed(isolated)
    call(isolated, BASE + "decision", dict(ref, action="approve", confirmed=True))
    feature = Opened(isolated, ref["id"], "owner", isolated[0])
    keys, write = set(), isolated[0].client.transact_write_items

    def record(**kwargs):
        for action in kwargs["TransactItems"]:
            ((_, part),) = action.items()
            keys.add((part.get("Key") or part["Item"])["pk"]["S"])
        return write(**kwargs)

    monkeypatch.setattr(isolated[0].client, "transact_write_items", record)
    assert not feature.answer()["already_counted"]
    assert feature.answer()["already_counted"]
    assert keys == {"SETUP", "OP"} and feature.total() == 0
    call(isolated, BASE + "decision", dict(ref, version=2, action="withdraw", confirmed=True))
    assert feature.refused() == (404, "UNAVAILABLE")


@pytest.mark.parametrize("used", [False, True])
def test_no_active_ledger_serves_the_old_features(opened, monkeypatch, used):
    """Neither their row nor their mark on an article takes a condition away."""
    row = products.batch([ITEM], "owner", opened.article()["grant"], early.START)
    (feature,) = row["records"]
    row["records"][feature].update(state="PUBLISHED", at=early.START.isoformat())
    Store.commit(Store(opened.store.client, opened.store.settings), row)
    assert opened.refused(entry_id=feature) == (404, "UNAVAILABLE")
    with pytest.raises(ApiError, match="UNAVAILABLE"):
        call(opened.ledger, "v1/news/" + feature, user=opened.user)
    public = Desk.publication

    def marked(self, key):
        item, news = public(self, key)
        return dict(item, private_feature=True), news

    monkeypatch.setattr(Desk, "publication", marked)
    if used:
        opened.answer()
    before_transaction(opened, monkeypatch, opened.withdraw)
    assert opened.refused() == (404, "UNAVAILABLE")
    assert (opened.total(), opened.used()) == (int(used), [used])


def test_the_real_end_of_the_rights_passes_during_the_grading(isolated, monkeypatch):
    """No row changes at that moment, so the write itself could not notice it."""
    soon = NOW + timedelta(minutes=5)
    prepare(isolated, monkeypatch, ends=(soon, END), with_question=True)
    decide(isolated, "approve_both")
    publish(isolated)
    opened = Opened(isolated, A, "owner", desk(isolated).store)
    for used in (False, True):
        isolated[1].at = NOW
        with monkeypatch.context() as patch:
            after_grading(patch, lambda: setattr(isolated[1], "at", soon))
            assert opened.refused() == (404, "UNAVAILABLE")
        isolated[1].at = NOW
        assert (opened.total(), opened.used()) == (int(used), [used])
        assert opened.answer()["already_counted"] is used


@pytest.fixture
def local_database(request, monkeypatch):
    """The same ledgers on DynamoDB Local, whose transactions really run at the same time."""
    if not request.config.getoption("--dynamodb-local"):
        pytest.skip("requires DynamoDB Local")
    monkeypatch.setattr(test_operations, "fixture_client", lambda: fixture_client(LOCAL_ENDPOINT))
    yield
    client = fixture_client(LOCAL_ENDPOINT)
    client.delete_table(TableName=OperationsLedger.table)
    client.close()


def together(opened, monkeypatch, *requests):
    """Hold every first transaction back until all of them have read and graded."""
    client, barrier, local = opened.store.client, Barrier(len(requests)), threading.local()
    write = client.transact_write_items

    def wait(**kwargs):
        if not getattr(local, "met", False):
            local.met = True
            barrier.wait(timeout=10)
        return write(**kwargs)

    with monkeypatch.context() as patch, ThreadPoolExecutor(len(requests)) as pool:
        patch.setattr(client, "transact_write_items", wait)
        running = [pool.submit(send) for send in requests]
        return [future.result(timeout=20) for future in running]


def test_local_answers_on_one_receipt(local_database, opened, monkeypatch):
    results = together(
        opened,
        monkeypatch,
        lambda: opened.answer(choice=0, reason=1),
        lambda: opened.answer(choice=2, reason=2),
    )
    assert sorted(r["already_counted"] for r in results) == [False, True]
    assert (opened.total(), opened.used()) == (1, [True])
    for got, sent in zip(
        results, (dict(choice=0, reason=1), dict(choice=2, reason=2)), strict=True
    ):
        assert dict(got, already_counted=True) == opened.answer(**sent)


@pytest.mark.parametrize("opened", ["daily"], indirect=True)
def test_local_answers_of_two_readers(local_database, opened, monkeypatch):
    other, _ = opened.open(TWO)
    results = together(opened, monkeypatch, opened.answer, lambda: opened.answer(user=TWO, **other))
    assert [r["already_counted"] for r in results] == [False, False]
    assert (opened.total(), opened.used()) == (2, [True, True])


@pytest.mark.parametrize("used", [False, True])
@pytest.mark.parametrize("change", ["withdraw", "revoke"])
def test_local_answer_after_the_article_closed(local_database, opened, monkeypatch, change, used):
    if used:
        opened.answer()
    before_transaction(opened, monkeypatch, getattr(opened, change))
    assert opened.refused() == (404, "UNAVAILABLE")
    assert (opened.total(), opened.used()) == (int(used), [used])


@pytest.mark.parametrize("opened", ["daily"], indirect=True)
@pytest.mark.parametrize("used", [False, True])
def test_local_answer_after_joining_the_trial(local_database, opened, monkeypatch, used):
    if used:
        opened.answer()
    enroll = dict(pk=trial.CONFIG, sk=trial._id(ONE))
    before_transaction(opened, monkeypatch, lambda: opened.store.commit(enroll))
    assert opened.refused() == (403, "FORBIDDEN")
    assert (opened.total(), opened.used()) == (int(used), [used])
