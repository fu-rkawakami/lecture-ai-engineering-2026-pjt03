"""An answer is returned only while its article, its permission and its receipt still hold."""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from functools import partial
from threading import Barrier

import pytest
import test_operations
from botocore.exceptions import ReadTimeoutError
from manual_case import RUN, current
from test_approval_target import A, B, decide, desk, prepare, publish
from test_current_counts import withdraw_source
from test_daily_cycle import MORNING
from test_early_operations import isolated as isolated
from test_interests import ONE, TWO
from test_ledger_pin import change
from test_manual_visibility import DUE_DAY, END, NOW, _build_release_article
from test_operations import call, mock_services, start, wake
from test_operations import env as env
from test_owner_products import BASE, ITEM, seed
from test_reapproval import full_text, paper

from pjt03.adapters.dynamo import Conflict, Store, pack
from pjt03.adapters.dynamo import test_client as fixture_client
from pjt03.common.clock import millis
from pjt03.common.config import LOCAL_ENDPOINT, Hold, OperationsLedger, digest, encoded
from pjt03.daily import early
from pjt03.daily.approval import article_seal, proof_binding
from pjt03.daily.desk import Desk
from pjt03.daily.publication import _snapshot_digest, _version_token, publication_metrics
from pjt03.operations import api, manual, products, shared_run, trial
from pjt03.reader import views
from pjt03.reader.contract import ApiError
from pjt03.reader.service import Reader

ENDED = "OPERATION_EXPIRED"
WAITS = [0.04, 0.08, 0.16, 0.32, 0.64, 0.64, 0.64]  # Seconds. At most 2.52 together.


@pytest.fixture(autouse=True)
def waits(monkeypatch):
    """The longest wait that each lost race allows. No test really waits."""
    made = []

    def longest(low, high):
        assert low == 0
        return high

    monkeypatch.setattr(api, "uniform", longest)
    monkeypatch.setattr(api, "sleep", made.append)
    return made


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
        base, clock = self.ledger
        ledger = Store(base.client, base.settings), clock  # As the service does for each request.
        return call(ledger, self.path, dict(self.body, **changes), user=user or self.user)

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
            if getattr(self.store, "target", None) is not None:
                from pjt03.operations import releases

                releases.revoke(desk(self.ledger), self.key, self.article()["revision"])
            else:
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


def during_the_wait(opened, monkeypatch, action):
    """Lose one race, and act while the reader waits for the next try."""
    waited = []

    def wait(seconds):
        waited.append(seconds)
        action()

    monkeypatch.setattr(api, "sleep", wait)
    touch = partial(change, opened.store, "SETUP", "READY", count=7)
    before_transaction(opened, monkeypatch, touch)
    return waited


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


@pytest.mark.parametrize("used", [False, True])
@pytest.mark.parametrize("hidden", [False, True])
def test_a_receipt_that_ends_before_the_grading_is_done(opened, monkeypatch, hidden, used):
    """Inside the grading, just before it looks at the clock for the last time."""
    issued = opened.clock.at
    if used:
        opened.answer()
    feedback = views.feedback

    def late(*args, **kwargs):
        opened.clock.at = issued + timedelta(minutes=15)
        if hidden:
            opened.withdraw()
        return feedback(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(views, "feedback", late)
        assert opened.refused() == ((404, "UNAVAILABLE") if hidden else (409, ENDED))
    opened.clock.at = issued
    assert (opened.total(), opened.used()) == (int(used), [used])


def at_the_write(opened, monkeypatch, moment, action):
    """Just before the request is sent, or while the database is already working on it."""
    if moment == "sending":
        before_transaction(opened, monkeypatch, action)
        return
    kind = shared_run.Scoped if opened.manual else Store
    write = Store._transact

    def late(self, *args):
        monkeypatch.setattr(kind, "_transact", write)
        action()
        return write(self, *args)

    monkeypatch.setattr(kind, "_transact", late)


def check_an_end(opened, monkeypatch, moment, used, end, expected):
    issued = opened.clock.at
    if used:
        opened.answer()
    sent, write = [], opened.store.client.transact_write_items

    def count(**kwargs):
        sent.append(1)
        return write(**kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(opened.store.client, "transact_write_items", count)
        at_the_write(opened, patch, moment, lambda: setattr(opened.clock, "at", end))
        assert opened.refused() == expected
    opened.clock.at = issued
    # A saved answer stays counted once, and nobody has seen its result.
    saved = used or moment == "sending"
    assert len(sent) == (moment == "sending")
    assert (opened.total(), opened.used()) == (int(saved), [saved])
    assert opened.answer()["already_counted"] is saved
    assert opened.total() == 1


@pytest.mark.parametrize("moment", ["before", "sending"])
@pytest.mark.parametrize("used", [False, True])
def test_a_receipt_that_ends_at_the_write(opened, monkeypatch, used, moment):
    end = opened.clock.at + timedelta(minutes=15)
    check_an_end(opened, monkeypatch, moment, used, end, (409, ENDED))


@pytest.mark.parametrize("moment", ["before", "sending"])
@pytest.mark.parametrize("used", [False, True])
@pytest.mark.parametrize("minutes", [5, 15])
@pytest.mark.parametrize("pinned", [False, True])
def test_rights_that_end_at_the_write(isolated, monkeypatch, pinned, minutes, used, moment):
    """They end before the receipt, or together with it. Neither end changes any row."""
    end = NOW + timedelta(minutes=minutes)
    prepare(isolated, monkeypatch, ends=(end, END), pinned=pinned, with_question=True)
    decide(isolated, "approve_both")
    publish(isolated)
    opened = Opened(isolated, A, "owner", desk(isolated).store)
    check_an_end(opened, monkeypatch, moment, used, end, (404, "UNAVAILABLE"))


def only_receipt(opened, at):
    """Open the article again at that moment. The receipt of its first opening has long ended."""
    store = opened.store
    for row in list(store.query("OP", "")):
        store.client.delete_item(TableName=store.table, Key=store.key("OP", row["sk"]))
    opened.clock.at = at
    opened.body, opened.path = opened.open()


@pytest.mark.parametrize("moment", ["before", "sending"])
@pytest.mark.parametrize("used", [False, True])
@pytest.mark.parametrize("kind", ["paper", "full_text"])
def test_other_manual_articles_that_end_at_the_write(isolated, monkeypatch, kind, used, moment):
    """A paper ends with its storage alone, a whole page with the permission to publish it."""
    end = NOW + timedelta(minutes=5, milliseconds=900)
    if kind == "paper":
        key = paper(isolated, monkeypatch)["id"]
        move_to = current(isolated).day + timedelta(days=1)
    else:
        key, move_to = A, DUE_DAY
        prepare(isolated, monkeypatch, with_question=True)
        full_text(isolated, end)
    decide(isolated, "approve_both", key)
    assert key in publish(isolated, move_to)["ids"]
    opened = Opened(isolated, key, "owner", desk(isolated).store)
    if kind == "paper":
        end = datetime.fromtimestamp(opened.article()["retention_until"], UTC)
        only_receipt(opened, end - timedelta(minutes=5))
    check_an_end(opened, monkeypatch, moment, used, end, (404, "UNAVAILABLE"))


def naming(issue, row):
    """As if the morning had published this article after the others."""
    grant, day = issue["grant"], issue["sk"]
    found = {**dict(zip(issue["ids"], issue["seals"], strict=True)), row["sk"]: row["seal"]}
    tokens = [_version_token(grant, day, key, seal) for key, seal in found.items()]
    saved = {k: v for k, v in issue["publication_snapshot"].items() if k != "digest"}
    saved.update(expected=tokens, approved=sorted(tokens))
    saved.update(approved_at_cutoff=len(tokens), publishable_at_release=len(tokens))
    saved["digest"] = _snapshot_digest(grant, day, issue["cutoff"], saved)
    issue.update(ids=[*found], seals=[*found.values()], publication_snapshot=saved)
    assert publication_metrics(issue)["publication_integrity"] == "OK"
    return issue


def add_official(store, **ends):
    """A published official article in the daily ledger. Its `rights` or its `plan` may end early."""
    setup = store.get("SETUP", "READY")
    ends = {
        name: millis(ends[name]) if name in ends else setup["until"] for name in ("rights", "plan")
    }
    plan = dict(until=ends["plan"])
    row = _build_release_article(A, grant=setup["grant"], plan=plan)
    rights = row["release"]["rights"]
    rights["until"] = ends["rights"]
    row.update(state="PUBLISHED", listed=str(MORNING.date()), rank=2, published_revision=1)
    row["proof_binding"] = proof_binding(row)
    row["seal"] = article_seal(row)
    setup.update(
        discovery_plan=plan,
        primary_approvals=[rights["approval"]],
        release_grants={rights["approval"]: digest(encoded(rights))},
    )
    store.commit(setup, row, naming(store.get("ISSUE", row["listed"]), row))


@pytest.mark.parametrize("opened", ["daily"], indirect=True)
@pytest.mark.parametrize("moment", ["before", "sending"])
@pytest.mark.parametrize("used", [False, True])
@pytest.mark.parametrize("kind", ["service", "rights", "plan"])
def test_daily_articles_that_end_at_the_write(opened, monkeypatch, kind, used, moment):
    """A paper ends with the service itself, an official article also with its own permissions."""
    end = MORNING + timedelta(days=16)
    if kind != "service":
        end = MORNING + timedelta(minutes=5)
        add_official(opened.store, **{kind: end})
        opened.key = A
    only_receipt(opened, end - timedelta(minutes=5))
    check_an_end(opened, monkeypatch, moment, used, end, (404, "UNAVAILABLE"))


@pytest.mark.parametrize("opened", ["daily"], indirect=True)
@pytest.mark.parametrize("moment", ["before", "sending"])
@pytest.mark.parametrize("used", [False, True])
def test_the_end_of_the_service_holds_without_the_receipt(opened, monkeypatch, used, moment):
    """Not a receipt as it is issued. Its end is moved by hand, 10 minutes past the service."""
    end = MORNING + timedelta(days=16)
    only_receipt(opened, end - timedelta(minutes=5))
    (row,) = opened.store.query("OP", "")
    opened.store.commit(dict(row, expires_at=int(end.timestamp()) + 600))
    check_an_end(opened, monkeypatch, moment, used, end, (404, "UNAVAILABLE"))


def test_the_last_check_neither_reads_nor_writes(opened, monkeypatch):
    client, inside, calls = opened.store.client, [], []
    check = api._still_open

    def watched(*args):
        inside.append(1)
        check(*args)
        inside.pop()

    monkeypatch.setattr(api, "_still_open", watched)
    for name in ("get_item", "query", "put_item", "update_item", "transact_write_items"):
        send = getattr(client, name)

        def record(send=send, **kwargs):
            calls.append(bool(inside))
            return send(**kwargs)

        monkeypatch.setattr(client, name, record)
    assert not opened.answer()["already_counted"]
    assert opened.answer()["already_counted"]
    assert len(calls) > 20 and not any(calls)


@pytest.mark.parametrize("fails", ["refused", "conflict", "lost", "answered"])
def test_a_check_ends_with_its_own_write(opened, monkeypatch, fails):
    """On one store, neither a refusal nor a failure leaves it behind for the next write."""
    store, checked = opened.store, []
    store.commit(dict(pk="STATS", sk="probe"))

    def check():
        checked.append(1)
        if fails == "refused":
            raise ApiError(409, ENDED)

    def write(**conditions):
        row = store.get("STATS", "probe")
        if fails == "conflict" and conditions:
            row["revision"] += 1
        store.commit(row, **conditions)

    before = opened.store.get("STATS", "probe")["revision"]
    with monkeypatch.context() as patch:
        if fails == "lost":

            def lost(**kwargs):
                raise ReadTimeoutError(endpoint_url="https://dynamodb.invalid")

            patch.setattr(store.client, "transact_write_items", lost)
        if fails == "answered":
            write(before_send=check)
        else:
            with pytest.raises((ApiError, Conflict, ReadTimeoutError)):
                write(before_send=check)
    assert checked == [1]
    saved = before + (fails == "answered")
    assert store.get("STATS", "probe")["revision"] == saved
    write()
    store.erase(
        "Delete",
        dict(
            TableName=store.table,
            Key=store.key("STATS", "probe"),
            ConditionExpression="#rev = :rev",
            ExpressionAttributeNames={"#rev": "revision"},
            ExpressionAttributeValues=pack({":rev": saved + 1}),
        ),
    )
    assert checked == [1] and not store.get("STATS", "probe")


@pytest.mark.parametrize("opened", ["daily"], indirect=True)
@pytest.mark.parametrize("used", [False, True])
@pytest.mark.parametrize("ends_first", [False, True])
def test_two_answers_on_one_store_keep_their_own_checks(opened, monkeypatch, used, ends_first):
    """Only one receipt has ended when both are about to be sent, each in its own thread."""
    issued = opened.clock.at
    opened.clock.advance(300)
    other, _ = opened.open(TWO)
    if used:
        opened.answer()
        opened.answer(user=TWO, **other)
    store, write = opened.ledger[0], Store._transact
    arrived, local = Barrier(2), threading.local()
    first_done = threading.Event()

    def meet(self, *args):
        """Both requests are inside, with their checks, before either of them goes on."""
        if arrived.wait(timeout=10) == 0:
            opened.clock.at = issued + timedelta(minutes=15)
        arrived.wait(timeout=10)
        if local.ended is not ends_first:
            first_done.wait(timeout=10)
        try:
            return write(self, *args)
        finally:
            first_done.set()

    def send(ended):
        local.ended = ended
        body = opened.body if ended else dict(opened.body, **other)
        try:
            return call((store, opened.clock), opened.path, body, user=ONE if ended else TWO)
        except ApiError as exc:
            return exc.status, exc.code

    with monkeypatch.context() as patch, ThreadPoolExecutor(2) as pool:
        patch.setattr(Store, "_transact", meet)
        late, fine = pool.map(send, [True, False])
    assert late == (409, ENDED) and fine["already_counted"] is used
    assert opened.total() == (2 if used else 1)
    # A later write of the same store carries neither check.
    store.commit(dict(pk="STATS", sk="probe"))


@pytest.mark.parametrize("used", [False, True])
@pytest.mark.parametrize("read", [1, 2])
def test_a_harmless_change_of_the_settings_is_a_conflict(opened, monkeypatch, read, used):
    """The write names the settings read before the article, not any that were read since."""
    if used:
        opened.answer()
    before = opened.store.get("SETUP", "READY")["revision"]
    public, reads, named = Desk.publication, [], []

    def then_change(self, key):
        result = public(self, key)
        reads.append(1)
        if len(reads) == read:
            change(opened.store, "SETUP", "READY", count=7)
        return result

    write = opened.store.client.transact_write_items

    def record(**kwargs):
        for action in kwargs["TransactItems"]:
            values = action.get("ConditionCheck", {}).get("ExpressionAttributeValues", {})
            if ":setup_rev" in values:
                named.append(int(values[":setup_rev"]["N"]))
        return write(**kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(opened.store.client, "transact_write_items", record)
        patch.setattr(Desk, "publication", then_change)
        assert opened.answer()["already_counted"] is used
    assert (named, len(reads)) == ([before, before + 1], 4)
    assert (opened.total(), opened.used()) == (1, [True])


def test_the_last_moment_of_a_receipt(opened):
    opened.clock.advance(899)
    assert not opened.answer()["already_counted"]
    assert opened.answer()["already_counted"]
    assert opened.total() == 1


def test_an_ended_receipt_comes_before_an_old_question(opened):
    old = dict(question_version="0" * 64)
    assert opened.refused(**old) == (409, "STALE_QUESTION")
    opened.clock.advance(900)
    assert opened.refused(**old) == (409, ENDED)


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
def test_a_change_that_keeps_the_article_public_only_repeats_the_reads(
    opened, monkeypatch, used, waits
):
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

    waiting = before_transaction(opened, monkeypatch, touch, times=api.TRIES - 1)
    got = opened.answer(reason=2)
    assert got["already_counted"] is used and not waiting
    assert opened.total() == 1 and waits == WAITS
    assert dict(got, already_counted=True) == opened.answer(reason=2)
    assert waits == WAITS  # A request that meets nobody does not wait.


@pytest.mark.parametrize("used", [False, True])
@pytest.mark.parametrize("change", ["withdraw", "revoke"])
def test_an_article_closed_during_the_wait_is_found_at_once(opened, monkeypatch, change, used):
    if used:
        opened.answer()
    waited = during_the_wait(opened, monkeypatch, getattr(opened, change))
    assert opened.refused() == (404, "UNAVAILABLE")
    assert (waited, opened.total(), opened.used()) == (WAITS[:1], int(used), [used])


@pytest.mark.parametrize("used", [False, True])
def test_a_receipt_that_ends_during_the_wait_is_found_at_once(opened, monkeypatch, used):
    if used:
        opened.answer()
    issued = opened.clock.at
    waited = during_the_wait(opened, monkeypatch, lambda: opened.clock.advance(900))
    assert opened.refused() == (409, ENDED)
    opened.clock.at = issued  # An ended row is no longer listed.
    assert (waited, opened.total(), opened.used()) == (WAITS[:1], int(used), [used])


def test_a_receipt_used_during_the_wait_is_not_counted_again(opened, monkeypatch):
    first = []
    waited = during_the_wait(opened, monkeypatch, lambda: first.append(opened.answer(choice=2)))
    assert opened.answer()["already_counted"] and not first[0]["already_counted"]
    assert (waited, opened.total(), opened.used()) == (WAITS[:1], 1, [True])


@pytest.mark.parametrize("opened", ["daily"], indirect=True)
def test_an_answer_after_midnight_counts_for_the_later_day(opened, monkeypatch):
    midnight = (MORNING + timedelta(days=1)).replace(hour=0)
    opened.clock.at = midnight - timedelta(milliseconds=1)
    opened.body, _ = opened.open()
    waited = during_the_wait(opened, monkeypatch, lambda: setattr(opened.clock, "at", midnight))
    assert not opened.answer()["already_counted"] and waited == WAITS[:1]
    (row,) = [r for r in opened.store.query("STATS", "") if "answers" in r]
    assert row["sk"].startswith(f"{midnight.date()}#ANSWERS#") and row["answers"] == 1


@pytest.mark.parametrize("used", [False, True])
def test_the_last_lost_race_returns_no_result(opened, monkeypatch, used, waits):
    if used:
        opened.answer()
    tries = []

    def busy():
        tries.append(1)
        change(opened.store, "SETUP", "READY", count=len(tries))

    before_transaction(opened, monkeypatch, busy, times=api.TRIES)
    with pytest.raises(Conflict):
        opened.answer()
    assert (len(tries), opened.total(), opened.used()) == (api.TRIES, int(used), [used])
    assert waits == WAITS  # Not once more after the last try.
    assert opened.answer()["already_counted"] is used
    assert opened.total() == 1


@pytest.mark.parametrize("saved", [False, True])
def test_a_lost_response_is_not_sent_again(opened, monkeypatch, saved, waits):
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
    assert (len(sent), opened.total()) == (1, int(saved)) and not waits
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
    if opened.manual and getattr(opened.store, "target", None) is not None:
        pks = [c["Key"]["pk"]["S"] for c in checks]
        assert not any(pk.startswith("SIM#") and pk.endswith("#NEWS") for pk in pks)
        assert not any(pk.startswith("SIM#") and pk.endswith("#ISSUE") for pk in pks)
        expected = {"NEWS", "ISSUE", "STOP", "SETUP", "OWNER_SETUP"} | ({"OP"} if used else set())
        assert set(named) == expected
        read_news_checks = [
            c
            for c in checks
            if c["Key"]["pk"]["S"].startswith("READ#") and c["Key"]["pk"]["S"].endswith("#NEWS")
        ]
        assert len(read_news_checks) == 2
        body_check = next(c for c in read_news_checks if not c["Key"]["sk"]["S"].endswith("#Q"))
        q_check = next(c for c in read_news_checks if c["Key"]["sk"]["S"].endswith("#Q"))
        assert body_check["ExpressionAttributeValues"] == pack({":rev": 1})
        assert q_check["ConditionExpression"] == "attribute_not_exists(pk)"
        stop_checks = [c for c in checks if c["Key"]["pk"]["S"].endswith("#STOP")]
        assert any(
            c["Key"]["sk"]["S"] == f"ARTICLE#{opened.key}"
            and c["ConditionExpression"] == "attribute_not_exists(pk)"
            for c in stop_checks
        )
    else:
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
