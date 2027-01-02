"""A page, its receipt and its view are kept together, and only while the article is public."""

from datetime import datetime, timedelta

import pytest
from botocore.exceptions import ReadTimeoutError
from test_answer_race import (
    ENDED,
    WAITS,
    Opened,
    at_the_write,
    before_transaction,
    during_the_wait,
    local_database,
    together,
    waits,
)
from test_approval_target import A, decide, desk, prepare, publish
from test_daily_cycle import MORNING
from test_early_operations import isolated as isolated
from test_interests import ONE, TWO
from test_ledger_pin import change
from test_manual_visibility import END, NOW
from test_operations import call, mock_services, start, wake
from test_operations import env as env
from test_owner_products import BASE, seed

from pjt03.adapters.dynamo import Conflict, Store, pack
from pjt03.common.config import Hold
from pjt03.daily.desk import Desk
from pjt03.operations import api, trial
from pjt03.reader.contract import ApiError
from pjt03.reader.service import Reader

local_database, waits = local_database, waits  # Fixtures of the answers.
GONE = (404, "UNAVAILABLE")


class Page(Opened):
    def open(self, user=None):
        return None, None  # Nothing is opened until a test does so.

    def read(self, user=None, query=""):
        base, clock = self.ledger
        ledger = Store(base.client, base.settings), clock  # As the service does for each request.
        return call(ledger, "v1/news/" + self.key, user=user or self.user, query=query)

    def refused(self, **options):
        with pytest.raises(ApiError) as exc:
            self.read(**options)
        return exc.value.status, exc.value.code

    @property
    def day(self):
        return self.article()["listed"]

    def stat(self):
        return self.store.get("STATS", f"{self.day}#{self.key}")

    def saved(self):
        """The views of this article and the receipts of any article."""
        return self.stat().get("views", 0), len(list(self.store.query("OP", "")))

    def key_of_stat(self):
        return self.store.key("STATS", f"{self.day}#{self.key}")

    def put(self, item):
        """A row exactly as some writer left it, in the form of the database."""
        item = self.key_of_stat() | item
        self.store.client.put_item(TableName=self.store.table, Item=item)

    def raw(self):
        found = self.store.client.get_item(TableName=self.store.table, Key=self.key_of_stat())
        return {k: v for k, v in found["Item"].items() if k not in ("pk", "sk")}

    def old_add(self):
        """The current way for ordinary readers. It never looks at a revision."""
        self.store.client.update_item(
            TableName=self.store.table,
            Key=self.store.key("STATS", f"{self.day}#{self.key}"),
            UpdateExpression="ADD #metric :one",
            ExpressionAttributeNames={"#metric": "views"},
            ExpressionAttributeValues=pack({":one": 1}),
        )

    def old_save(self):
        """The current way of the owner's manual run, which does save a revision."""
        row = self.stat() or dict(pk="STATS", sk=f"{self.day}#{self.key}")
        self.store.commit(dict(row, views=row.get("views", 0) + 1))


@pytest.fixture(params=["manual", "pinned", "daily"])
def ledger_name(request):
    return request.param


@pytest.fixture(params=[True, False], ids=["question", "plain"])
def asks(request):
    return request.param


@pytest.fixture
def page(request, monkeypatch, ledger_name, asks):
    action = "approve_both" if asks else "approve"
    if ledger_name == "daily":
        ledger = request.getfixturevalue("env")
        mock_services(ledger, monkeypatch)
        start(ledger)
        assert wake(ledger) == "DONE"
        (draft,) = call(ledger, "admin/desk")["articles"]
        body = dict(id=draft["id"], version=draft["version"], action=action, reason="確認")
        body.update(confirmed=True, confirmed_article_format="legacy")
        call(ledger, "admin/decision", body)
        ledger[1].at = MORNING
        assert wake(ledger) == "PUBLISHED"
        return Page(ledger, draft["id"], ONE, ledger[0])
    ledger = request.getfixturevalue("isolated")
    prepare(ledger, monkeypatch, pinned=ledger_name == "pinned", with_question=asks)
    decide(ledger, action)
    assert publish(ledger)["ids"] == [A]
    return Page(ledger, A, "owner", desk(ledger).store)


only_questions = pytest.mark.parametrize("asks", [True], indirect=True)
only_daily = pytest.mark.parametrize("ledger_name", ["daily"], indirect=True)


def after_reading(monkeypatch, action):
    read = Reader.detail

    def late(self, *args, **kwargs):
        result = read(self, *args, **kwargs)
        monkeypatch.setattr(Reader, "detail", read)
        action()
        return result

    monkeypatch.setattr(Reader, "detail", late)


@pytest.mark.parametrize("moment", ["read", "writing"])
@pytest.mark.parametrize("change", ["withdraw", "revoke"])
def test_an_article_closed_while_it_was_read_is_never_shown(page, monkeypatch, change, moment):
    act = getattr(page, change)
    if moment == "read":
        after_reading(monkeypatch, act)
    else:
        before_transaction(page, monkeypatch, act)
    assert page.refused() == GONE
    assert page.saved() == (0, 0)


@pytest.mark.parametrize("read", [1, 2])
@pytest.mark.parametrize("change", ["withdraw", "revoke"])
def test_a_later_revision_is_never_the_condition(page, monkeypatch, change, read):
    public, reads = Desk.publication, []

    def then_close(self, key):
        result = public(self, key)
        reads.append(1)
        if len(reads) == read:
            getattr(page, change)()
        return result

    monkeypatch.setattr(Desk, "publication", then_close)
    assert page.refused() == GONE and len(reads) >= read
    assert page.saved() == (0, 0)


def test_one_write_holds_the_receipt_the_view_and_every_condition(page, monkeypatch, asks):
    row = page.article()
    row.setdefault("published_revision", row["revision"])
    page.store.commit(row)  # The version on the screen now differs from the stored one.
    page.read()
    seen, write = [], page.store.client.transact_write_items

    def record(**kwargs):
        seen.append(kwargs["TransactItems"])
        return write(**kwargs)

    monkeypatch.setattr(page.store.client, "transact_write_items", record)
    data = page.read()
    assert ("operation" in data) is asks
    (actions,) = seen
    writes = [a["Put"]["Item"]["pk"]["S"].split("#")[-1] for a in actions if "Put" in a]
    assert sorted(writes) == (["OP", "STATS"] if asks else ["STATS"])
    checks = [a["ConditionCheck"] for a in actions if "ConditionCheck" in a]
    named = {c["Key"]["pk"]["S"].split("#")[-1]: c for c in checks}
    if page.manual and getattr(page.store, "target", None) is not None:
        pks = [c["Key"]["pk"]["S"] for c in checks]
        assert not any(pk.startswith("SIM#") and pk.endswith("#NEWS") for pk in pks)
        assert not any(pk.startswith("SIM#") and pk.endswith("#ISSUE") for pk in pks)
        assert set(named) == {"NEWS", "ISSUE", "STOP", "SETUP", "OWNER_SETUP"}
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
        assert any(
            c["Key"]["pk"]["S"].endswith("#STOP")
            and c["Key"]["sk"]["S"] == f"ARTICLE#{page.key}"
            and c["ConditionExpression"] == "attribute_not_exists(pk)"
            for c in checks
        )
        assert any(
            c["Key"]["pk"]["S"].endswith("#ISSUE")
            and c["Key"]["pk"]["S"].startswith("READ#")
            and c["ExpressionAttributeValues"] == pack({":rev": 1})
            for c in checks
        )
    else:
        assert set(named) == {"NEWS", "SETUP"} | ({"OWNER_SETUP"} if page.manual else {"TRIAL"})
        revision = pack({":rev": page.article()["revision"]})
        assert named["NEWS"]["ExpressionAttributeValues"] == revision
    assert page.saved() == (2, 2 * asks)


@only_questions
def test_the_receipt_of_a_page_can_be_answered(page):
    opened = Opened(page.ledger, page.key, page.user, page.store)
    assert not opened.answer()["already_counted"]
    assert opened.answer()["already_counted"]
    assert page.saved() == (1, 1) and page.total() == 1


@pytest.mark.parametrize("moment", ["before", "sending"])
@pytest.mark.parametrize("pinned", [False, True])
@pytest.mark.parametrize("action", ["approve", "approve_both"])
def test_rights_that_end_at_the_write(isolated, monkeypatch, pinned, action, moment):
    end = NOW + timedelta(minutes=5)
    both = action == "approve_both"
    prepare(isolated, monkeypatch, ends=(end, END), pinned=pinned, with_question=both)
    decide(isolated, action)
    publish(isolated)
    page = Page(isolated, A, "owner", desk(isolated).store)
    with monkeypatch.context() as patch:
        at_the_write(page, patch, moment, lambda: setattr(page.clock, "at", end))
        assert page.refused() == GONE
    page.clock.at = NOW
    # What was already sent stays counted. Nobody has seen the page.
    assert page.saved() == ((1, int(both)) if moment == "sending" else (0, 0))


@only_daily
@pytest.mark.parametrize("moment", ["before", "sending"])
def test_the_service_ends_at_the_write(page, monkeypatch, asks, moment):
    """An article without a question has no receipt that could end with the permission."""
    end = MORNING + timedelta(days=16)
    page.clock.at = start = end - timedelta(minutes=5)
    with monkeypatch.context() as patch:
        at_the_write(page, patch, moment, lambda: setattr(page.clock, "at", end))
        assert page.refused() == GONE
    page.clock.at = start
    sent = moment == "sending"
    views = page.store.get("STATS", f"{start.date()}#{page.key}").get("views", 0)
    assert (views, page.saved()[1]) == (int(sent), int(sent and asks))


@only_questions
@pytest.mark.parametrize("moment", ["before", "sending"])
def test_a_receipt_that_ends_at_the_write_is_not_handed_out(page, monkeypatch, moment):
    issued = page.clock.at
    end = issued + timedelta(minutes=15)
    with monkeypatch.context() as patch:
        at_the_write(page, patch, moment, lambda: setattr(page.clock, "at", end))
        assert page.refused() == (409, ENDED)
    page.clock.at = issued
    assert page.saved() == ((1, 1) if moment == "sending" else (0, 0))


@only_daily
def test_a_reader_enrolled_in_the_trial_meanwhile_is_refused(page, monkeypatch):
    enroll = dict(pk=trial.CONFIG, sk=trial._id(ONE))
    before_transaction(page, monkeypatch, lambda: page.store.commit(enroll))
    assert page.refused() == (403, "FORBIDDEN")
    assert page.saved() == (0, 0)


@only_daily
def test_only_ordinary_readers_are_counted(page, monkeypatch, asks):
    assert "operation" not in call(page.ledger, "probe/news/" + page.key, user="probe")
    assert page.saved() == (0, 0)
    page.read(user="owner")
    assert page.saved() == (0, int(asks))
    before_transaction(page, monkeypatch, page.withdraw)
    assert page.refused(user="owner") == GONE  # Not counted, but checked in the same way.
    assert page.saved() == (0, int(asks))


OTHERS = dict(  # Nothing writes these today. Each is kept in the very form it is stored in.
    unexpected={"NULL": True},
    expires_at={"N": "4"},
    sim_expires={"N": "1.5"},
    deep={"M": {"list": {"L": [{"NULL": True}, {"N": "0.25"}]}, "names": {"SS": ["a"]}}},
)


@pytest.mark.parametrize("others", [{}, OTHERS], ids=["usual", "others"])
@pytest.mark.parametrize("revision", [None, 1, 9])
@only_questions
def test_a_saved_row_is_raised_and_otherwise_kept(page, revision, others):
    row = dict(pack(dict(views=3, revision=revision)), **others)
    page.put(row)
    page.read()
    assert page.raw() == row | pack(dict(views=4, revision=(revision or 0) + 1))


@pytest.mark.parametrize(
    "before, after",
    [
        (None, dict(views=1)),
        (dict(views=4), dict(views=5)),
        (dict(views=4), dict(views=4, revision=1)),
        (dict(views=4, revision=9), dict(views=5, revision=9)),
        (dict(views=4, revision=9), dict(views=4, revision=10)),
        (dict(views=4, revision=9), dict(views=4)),
    ],
    ids=str,
)
@only_questions
def test_any_change_of_the_number_or_the_revision_is_a_conflict(page, monkeypatch, before, after):
    """Each is read again, and raised from what it then is. Nothing is overwritten."""
    if before is not None:
        page.put(pack(before))
    sent, write = [], page.store.client.transact_write_items

    def record(**kwargs):
        sent.append(1)
        return write(**kwargs)

    monkeypatch.setattr(page.store.client, "transact_write_items", record)
    before_transaction(page, monkeypatch, lambda: page.put(pack(after)))
    page.read()
    assert len(sent) == 2
    assert page.raw() == pack(dict(views=after["views"] + 1, revision=after.get("revision", 0) + 1))
    assert page.saved()[1] == 1


@pytest.mark.parametrize(
    "row",
    [
        {},  # A row with nothing but its key is not a missing row.
        dict(revision={"N": "9"}),
        *[dict(views=bad, revision={"N": "9"}) for bad in ({"N": "0"}, {"N": "-1"}, {"N": "1.5"})],
        *[dict(views=bad) for bad in ({"S": "4"}, {"BOOL": True}, {"NULL": True})],
        *[
            dict(views={"N": "4"}, revision=bad)
            for bad in ({"N": "0"}, {"N": "-1"}, {"NULL": True})
        ],
    ],
    ids=str,
)
@only_questions
def test_a_damaged_count_is_neither_used_nor_repaired(page, row):
    page.put(row)
    with pytest.raises(Hold, match="STORE_CONFLICT"):
        page.read()
    assert page.raw() == row and not list(page.store.query("OP", ""))


@only_questions
def test_no_view_is_lost_between_the_old_and_the_new_way(page, monkeypatch):
    """First view, both kinds of `ADD`, the old save, and two new ones at the same moment."""
    for meanwhile in (page.old_add, page.old_add, page.old_save, page.read):
        before_transaction(page, monkeypatch, meanwhile)
        page.read()
    assert page.stat()["views"] == 8


@only_questions
def test_a_harmless_change_only_repeats_the_reads(page, monkeypatch, waits):
    def touch():
        change(page.store, "SETUP", "READY", count=7)

    waiting = before_transaction(page, monkeypatch, touch, times=api.TRIES - 1)
    assert page.read()["operation"] and not waiting
    assert page.saved() == (1, 1)
    assert waits == WAITS
    page.read()
    assert waits == WAITS  # A request that meets nobody does not wait.


@pytest.mark.parametrize("change", ["withdraw", "revoke"])
def test_an_article_closed_during_the_wait_is_found_at_once(page, monkeypatch, change):
    waited = during_the_wait(page, monkeypatch, getattr(page, change))
    assert page.refused() == GONE
    assert waited == WAITS[:1] and page.saved() == (0, 0)


@only_daily
def test_a_reader_enrolled_during_the_wait_is_refused_at_once(page, monkeypatch):
    enroll = dict(pk=trial.CONFIG, sk=trial._id(ONE))
    waited = during_the_wait(page, monkeypatch, lambda: page.store.commit(enroll))
    assert page.refused() == (403, "FORBIDDEN")
    assert waited == WAITS[:1] and page.saved() == (0, 0)


@only_daily
@only_questions
def test_the_time_is_read_again_after_the_wait(page, monkeypatch):
    """The wait may pass midnight. The view and the receipt belong to the later day."""
    midnight = (MORNING + timedelta(days=1)).replace(hour=0)
    page.clock.at = midnight - timedelta(milliseconds=1)
    waited = during_the_wait(page, monkeypatch, lambda: setattr(page.clock, "at", midnight))
    data = page.read()
    assert waited == WAITS[:1]
    ends = datetime.fromisoformat(data["operation"]["operation_expires_at"])
    assert ends == midnight + timedelta(minutes=15)
    assert page.store.get("STATS", f"{midnight.date()}#{page.key}")["views"] == 1
    assert page.saved() == (0, 1)  # Nothing on the day before.


def test_the_last_lost_race_shows_nothing(page, monkeypatch, waits):
    waiting = before_transaction(page, monkeypatch, page.old_add, times=api.TRIES)
    with pytest.raises(Conflict):
        page.read()
    assert not waiting and page.saved() == (api.TRIES, 0)
    assert waits == WAITS  # Not once more after the last try.


@pytest.mark.parametrize("saved", [False, True])
def test_a_lost_response_is_not_counted_again(page, monkeypatch, saved, asks, waits):
    client, sent = page.store.client, []
    write = client.transact_write_items

    def lost(**kwargs):
        sent.append(1)
        if saved:
            write(**kwargs)
        raise ReadTimeoutError(endpoint_url="https://dynamodb.invalid")

    monkeypatch.setattr(client, "transact_write_items", lost)
    with pytest.raises(ReadTimeoutError):
        page.read()
    assert len(sent) == 1 and page.saved() == (int(saved), int(saved and asks))
    assert not waits


@only_questions
def test_a_wrong_request_is_refused_before_anything_is_read_or_saved(page, monkeypatch):
    monkeypatch.setattr(Desk, "publication", lambda *args: pytest.fail("read"))
    for query in ("x=1", "via=" + "x" * 500):
        assert page.refused(query=query) == (400, "INVALID_INPUT")
    assert page.saved() == (0, 0)


def test_an_old_owner_feature_is_still_shown(isolated, monkeypatch):
    ref = seed(isolated)
    call(isolated, BASE + "decision", dict(ref, action="approve", confirmed=True))
    keys, write = set(), isolated[0].client.transact_write_items

    def record(**kwargs):
        for action in kwargs["TransactItems"]:
            ((_, part),) = action.items()
            keys.add((part.get("Key") or part["Item"])["pk"]["S"])
        return write(**kwargs)

    monkeypatch.setattr(isolated[0].client, "transact_write_items", record)
    assert call(isolated, "v1/news/" + ref["id"])["operation"]
    assert keys == {"SETUP", "OP"} and not list(isolated[0].query("STATS", ""))


@only_daily
@only_questions
def test_local_views_of_two_readers(local_database, page, monkeypatch):
    first, second = together(page, monkeypatch, page.read, lambda: page.read(user=TWO))
    assert first["operation"] != second["operation"]
    assert page.saved() == (2, 2)


@only_questions
def test_local_views_by_the_old_and_the_new_way(local_database, page, monkeypatch):
    for meanwhile in (page.old_add, page.old_add, page.old_save, page.read):
        before_transaction(page, monkeypatch, meanwhile)
        page.read()
    assert page.stat()["views"] == 8


@pytest.mark.parametrize("change", ["withdraw", "revoke"])
def test_local_view_after_the_article_closed(local_database, page, monkeypatch, change):
    before_transaction(page, monkeypatch, getattr(page, change))
    assert page.refused() == GONE
    assert page.saved() == (0, 0)


@pytest.mark.parametrize("revision", [None, 9])
@only_questions
def test_local_saved_rows(local_database, page, revision):
    row = dict(pack(dict(views=3, revision=revision)), **OTHERS)
    page.put(row)
    page.read()
    assert page.raw() == row | pack(dict(views=4, revision=(revision or 0) + 1))


@only_daily
def test_local_view_after_joining_the_trial(local_database, page, monkeypatch):
    enroll = dict(pk=trial.CONFIG, sk=trial._id(ONE))
    before_transaction(page, monkeypatch, lambda: page.store.commit(enroll))
    assert page.refused() == (403, "FORBIDDEN")
    assert page.saved() == (0, 0)
