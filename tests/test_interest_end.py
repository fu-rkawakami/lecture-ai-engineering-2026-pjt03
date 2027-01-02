"""A choice is saved and returned only while its article may be read, in real time."""

from datetime import UTC, datetime, timedelta
from functools import partial
from types import SimpleNamespace

import pytest
from manual_case import current
from test_answer_race import (
    Opened,
    add_official,
    at_the_write,
    before_transaction,
    only_receipt,
    opened,
    waits,
)
from test_approval_target import A, decide, desk, prepare, publish
from test_daily_cycle import MORNING
from test_early_operations import isolated as isolated
from test_interests import ONE, TWO
from test_ledger_pin import change
from test_manual_visibility import END, NOW
from test_operation_end import PART, whole_page
from test_operations import call
from test_operations import env as env
from test_reapproval import paper

from pjt03.adapters.dynamo import Conflict, Store
from pjt03.common.config import Hold
from pjt03.daily.desk import Desk
from pjt03.operations import interests
from pjt03.reader.contract import ApiError

opened, waits = opened, waits  # Fixtures of the answers.
open_ledger = opened.__wrapped__
GONE = (404, "UNAVAILABLE")
only_daily = pytest.mark.parametrize("opened", ["daily"], indirect=True)


def minutes(number):
    return timedelta(minutes=number)


class Choice:
    def __init__(self, opened, monkeypatch):
        self.opened, self.store, self.clock = opened, opened.store, opened.clock
        self.sent, write = [], opened.store.client.transact_write_items

        def count(**kwargs):
            self.sent.append(1)
            return write(**kwargs)

        monkeypatch.setattr(opened.store.client, "transact_write_items", count)

    def ask(self, value=None, user=None):
        """Read the choice, or make it."""
        path = f"v1/news/{self.opened.key}/interest"
        user, version = user or self.opened.user, self.opened.body["entry_version"]
        if self.opened.manual and user != self.opened.user:  # Its entrance knows the owner only.
            board = desk(self.opened.ledger)
            return interests.state(board, self.clock, user, self.opened.key, version, value)[
                "interested"
            ]
        if value is None:
            ask = partial(call, query="entry_version=" + version)
        else:
            ask = partial(call, body=dict(entry_version=version, interested=value))
        return ask(self.opened.ledger, path, user=user)["interested"]

    def refused(self, *args, **kwargs):
        with pytest.raises(ApiError) as exc:
            self.ask(*args, **kwargs)
        return exc.value.status, exc.value.code

    def rows(self):
        return [list(self.store.query(pk, "INTEREST#")) for pk in ("OP", "STATS")]

    def saved(self):
        """How many readers chose it, by their own rows and by the total."""
        members, totals = self.rows()
        return sum(len(r["tokens"]) for r in members), sum(r["count"] for r in totals)

    def ends(self):
        return [{r["expires_at"] for r in rows} for rows in self.rows()]

    def set_end(self, pk, end):
        for row in list(self.store.query(pk, "INTEREST#")):
            self.store.commit(dict(row, expires_at=int(end.timestamp())))


@pytest.fixture
def choice(opened, monkeypatch):
    return Choice(opened, monkeypatch)


KINDS = ["service", "rights", "plan", "manual rights", "manual page", "manual paper"]


@pytest.fixture(params=KINDS)
def ending(request, monkeypatch):
    """A published article, five minutes before the first of its permissions ends."""
    kind, end = request.param, NOW + minutes(5) + PART
    if kind.startswith("manual"):
        ledger, key = request.getfixturevalue("isolated"), A
        if kind == "manual page":
            whole_page(ledger, monkeypatch, end)
        elif kind == "manual rights":
            prepare(ledger, monkeypatch, ends=(end, END), with_question=True)
            decide(ledger, "approve_both")
            publish(ledger)
        else:
            key = paper(ledger, monkeypatch)["id"]
            decide(ledger, "approve_both", key)
            publish(ledger, current(ledger).day + timedelta(days=1))
        opened = Opened(ledger, key, "owner", desk(ledger).store)
        if kind == "manual paper":
            end = datetime.fromtimestamp(opened.article()["retention_until"], UTC)
    else:
        daily = SimpleNamespace(param="daily", getfixturevalue=request.getfixturevalue)
        opened = open_ledger(daily, monkeypatch)
        end = MORNING + timedelta(days=16)
        if kind != "service":
            end = MORNING + minutes(5) + PART
            add_official(opened.store, **{kind: end})
            opened.key = A
    only_receipt(opened, end - minutes(5))
    return Choice(opened, monkeypatch), end.replace(microsecond=0)


@pytest.mark.parametrize("moment", ["before", "sending"])
@pytest.mark.parametrize("value", [True, False])
def test_an_article_that_ends_at_the_write(ending, monkeypatch, value, moment):
    choice, end = ending
    start = choice.clock.at
    if not value:
        assert choice.ask(True)
    sent, before = len(choice.sent), choice.saved()
    with monkeypatch.context() as patch:
        at_the_write(choice.opened, patch, moment, lambda: setattr(choice.clock, "at", end))
        assert choice.refused(value) == GONE
    choice.clock.at = start
    # A saved choice stays, once, and its reader was not told.
    done = moment == "sending"
    assert len(choice.sent) - sent == done
    assert choice.saved() == ((value, value) if done else before)
    assert choice.ask() is (value if done else not value)
    assert choice.ask(value) is value and choice.saved() == (value, value)
    assert len(choice.sent) - sent == 1
    assert choice.ends() == [{int(end.timestamp())}] * 2


@pytest.mark.parametrize("value", [None, True])
def test_an_article_that_ends_while_nothing_is_written(ending, monkeypatch, value):
    """Reading a choice, and sending the same one again."""
    choice, end = ending
    assert choice.ask(True)
    rows, sent, public = choice.rows(), len(choice.sent), Desk.publication
    assert choice.ask(value) and (choice.rows(), len(choice.sent)) == (rows, sent)

    def late(self, key):
        result = public(self, key)
        choice.clock.at = end
        return result

    start = choice.clock.at
    with monkeypatch.context() as patch:
        patch.setattr(Desk, "publication", late)
        assert choice.refused(value) == GONE
    choice.clock.at = start
    assert (choice.rows(), len(choice.sent)) == (rows, sent)


@pytest.mark.parametrize("value", [True, False])
def test_a_lost_race_is_not_sent_again_after_the_end(ending, monkeypatch, value):
    choice, end = ending
    start = choice.clock.at
    if not value:
        assert choice.ask(True)
    sent, before = len(choice.sent), choice.saved()

    def lose():
        change(choice.store, "SETUP", "READY", count=7)
        choice.clock.at = end

    with monkeypatch.context() as patch:
        before_transaction(choice.opened, patch, lose)
        assert choice.refused(value) == GONE
    choice.clock.at = start
    # The write that won, and the one that lost to it.
    assert len(choice.sent) - sent == 2 and choice.saved() == before


@only_daily
def test_a_daily_paper_outlives_the_plan_that_found_it(choice):
    add_official(choice.store, plan=MORNING)
    assert call(choice.opened.ledger, "v1/news/" + choice.opened.key, user=ONE)["article"]
    assert choice.ask(True) and choice.ask() and not choice.ask(False)
    assert choice.ends() == [{int((MORNING + timedelta(days=16)).timestamp())}] * 2


def test_a_manual_paper_outlives_the_plan_that_found_it(isolated, monkeypatch):
    key = paper(isolated, monkeypatch)["id"]
    decide(isolated, "approve_both", key)
    publish(isolated, current(isolated).day + timedelta(days=1))
    opened = Opened(isolated, key, "owner", desk(isolated).store)
    plan = opened.store.get("SETUP", "READY")["discovery_plan"]
    change(opened.store, "SETUP", "READY", discovery_plan=dict(plan, until=1))
    opened.open()
    choice = Choice(opened, monkeypatch)
    assert choice.ask(True) and choice.ask() and not choice.ask(False)
    assert choice.ends() == [{opened.article()["retention_until"]}] * 2


def test_rows_saved_with_a_later_end_bring_nothing_back(ending):
    """As they were saved before. Nothing repairs them, and nothing relies on their end."""
    choice, end = ending
    assert choice.ask(True)
    later = end + timedelta(days=10)
    for pk in ("OP", "STATS"):
        choice.set_end(pk, later)
    rows, sent = choice.rows(), len(choice.sent)
    assert choice.ask() and choice.ask(True)
    assert (choice.rows(), len(choice.sent)) == (rows, sent)
    start, choice.clock.at = choice.clock.at, end
    for value in (None, True, False):
        with pytest.raises((ApiError, Hold)) as exc:  # Nothing at all is served by then, or
            choice.ask(value)  # only this article is gone.
        assert isinstance(exc.value, Hold) or (exc.value.status, exc.value.code) == GONE
    choice.clock.at = start
    assert (choice.rows(), len(choice.sent)) == (rows, sent)
    assert not choice.ask(False) and choice.ends() == [{int(end.timestamp())}] * 2


@only_daily
def test_a_hidden_or_changed_article_is_never_counted_from_old_rows(choice):
    choice.ask(True)
    choice.set_end("OP", MORNING + timedelta(days=20))
    choice.set_end("STATS", MORNING + timedelta(days=20))
    board = partial(call, choice.opened.ledger, "admin/desk")
    assert board()["interests"]["articles"][0]["count"] == 1
    row = choice.opened.article()
    choice.store.commit(dict(row, published_revision=row["revision"] + 1))
    assert not board()["interests"]["articles"] and choice.refused()[0] == 409
    choice.opened.withdraw()
    assert not board()["interests"]["articles"] and choice.refused() == GONE


def same_row(choice, article):
    """Another reader whose choice is saved in the same row."""
    store = choice.store

    def row(user):
        token = interests.encoded([store.partition("OP"), user, article])
        return interests.digest(token)[:3]

    return next(
        u for u in map("fictional-{}".format, range(100_000)) if row(u) == row(choice.opened.user)
    )


def ticking(choice, monkeypatch, times):
    """Once the article has been read, every look at the clock takes the next of these times."""
    public, real, seen = Desk.publication, type(choice.clock).now, []

    def read(self, key):
        result = public(self, key)
        seen.append([])
        return result

    def now(self):
        if not seen:
            return real(self)
        seen[-1].append(times[min(len(seen[-1]), len(times) - 1)])
        return seen[-1][-1]

    monkeypatch.setattr(Desk, "publication", read)
    monkeypatch.setattr(type(choice.clock), "now", now)
    return seen


@pytest.mark.parametrize("value", [None, True, False])
def test_the_last_look_at_the_clock_decides(ending, monkeypatch, value):
    """The first look is just in time. A second one would be exactly at the end."""
    choice, end = ending
    assert choice.ask(True)
    rows, sent = choice.rows(), len(choice.sent)
    with monkeypatch.context() as patch:
        seen = ticking(choice, patch, [end - timedelta(seconds=1), end])
        if value is False:  # A change looks again before it is sent, and a manual run once more.
            assert choice.refused(value) == GONE
            (looks,) = seen
            assert looks[0] == end - timedelta(seconds=1) and set(looks[1:]) == {end}
        else:
            assert choice.ask(value) and seen == [[end - timedelta(seconds=1)]]
    assert (choice.rows(), len(choice.sent)) == (rows, sent)


@pytest.mark.parametrize("left", [30, 0])
def test_choices_that_end_before_their_total_are_left_alone(choice, left):
    """No write makes such rows. They are set by hand, and read before or after their end."""
    one = choice.opened.user
    assert choice.ask(True) and choice.ask(True, TWO)
    total = choice.rows()[1][0]
    mate = same_row(choice, total["sk"])
    assert choice.ask(True, mate)
    own = next(r for r in choice.rows()[0] if len(r["tokens"]) == 2)
    short = choice.clock.at + minutes(1)
    choice.store.commit(dict(own, expires_at=int(short.timestamp())))
    choice.clock.at = short - timedelta(seconds=left)
    sent, shown = len(choice.sent), left > 0

    def rows():
        """As they are stored. A manual run itself no longer shows the ended one."""
        sets = (Store.query(choice.store, pk, "INTEREST#") for pk in ("OP", "STATS"))
        return [list(found) for found in sets]

    stored = rows()
    assert [len(found) for found in stored] == [2, 1]
    for user in (one, mate):
        assert choice.ask(user=user) is shown and choice.ask(shown, user) is shown
        with pytest.raises(Conflict):
            choice.ask(not shown, user)
    assert (rows(), len(choice.sent)) == (stored, sent)

    def saved():
        members, totals = rows()
        return sum(len(r["tokens"]) for r in members), totals[0]["count"]

    # Readers in other rows go on, and keep the end of their total.
    assert not choice.ask(False, TWO) and saved() == (2, 2)
    assert choice.ask(True, TWO) and saved() == (3, 3)
    assert rows()[1][0]["expires_at"] == total["expires_at"]
    assert len(choice.sent) == sent + 2


@pytest.mark.parametrize("left", [30, 0])
def test_a_row_without_choices_may_be_used_anew(choice, left):
    """Nobody is counted in it, whether or not it has ended before its total."""
    assert choice.ask(True) and not choice.ask(False)
    short = choice.clock.at + minutes(1)
    choice.set_end("OP", short)
    choice.clock.at = short - timedelta(seconds=left)
    sent = len(choice.sent)
    assert not choice.ask() and choice.ask(True) and choice.ask()
    assert choice.saved() == (1, 1) and len(choice.sent) == sent + 1


def test_rows_that_have_both_ended_may_be_used_anew(choice):
    assert choice.ask(True)
    short = choice.clock.at + minutes(1)
    for pk in ("OP", "STATS"):
        choice.set_end(pk, short)
    choice.clock.at = short
    sent = len(choice.sent)
    assert not choice.ask() and choice.ask(True) and choice.ask()
    assert choice.saved() == (1, 1) and len(choice.sent) == sent + 1


def test_an_ended_choice_is_never_counted_twice(choice):
    """Also where the run itself no longer shows the ended row."""
    assert choice.ask(True)
    short = choice.clock.at + minutes(1)
    choice.set_end("OP", short)
    choice.clock.at = short
    sent = len(choice.sent)
    assert not choice.ask() and not choice.ask(False)
    with pytest.raises(Conflict):
        choice.ask(True)
    assert len(choice.sent) == sent and choice.rows()[1][0]["count"] == 1


@pytest.mark.parametrize("moment", ["before", "sending"])
@pytest.mark.parametrize("value", [True, False])
def test_a_choice_is_never_reported_from_a_total_that_has_ended(choice, monkeypatch, value, moment):
    """Its article goes on. Another reader chooses it, or the same one takes the choice back."""
    user = TWO if value else choice.opened.user
    assert choice.ask(True)
    (end,) = choice.ends()[1]
    short = (choice.clock.at + minutes(1)).replace(microsecond=0)
    for pk in ("OP", "STATS"):
        choice.set_end(pk, short)
    choice.clock.at = short - timedelta(seconds=1)
    sent = len(choice.sent)
    with monkeypatch.context() as patch:
        at_the_write(choice.opened, patch, moment, lambda: setattr(choice.clock, "at", short))
        if moment == "sending":
            with pytest.raises(Conflict):
                choice.ask(value, user)
        else:  # Nothing was sent yet, so it is counted anew.
            assert choice.ask(value, user) is value
    assert len(choice.sent) - sent == (value or moment == "sending")
    assert choice.ask(user=user) is (value and moment == "before")
    assert choice.ask(value, user) is value and choice.ask(user=user) is value
    if value:
        (total,) = choice.rows()[1]
        assert (total["count"], total["expires_at"]) == (1, end)


@only_daily
def test_a_total_that_ends_first_is_never_extended(choice):
    choice.ask(True)
    short = MORNING + minutes(1)
    choice.set_end("STATS", short)
    assert not choice.ask(False)
    assert choice.ends() == [{int(short.timestamp())}] * 2


@only_daily
def test_ordinary_rows_saved_at_different_times_are_never_stopped(choice):
    """The article's own end came nearer in between. Each row keeps the end it was saved with."""
    service = int((MORNING + timedelta(days=16)).timestamp())
    article = choice.opened.article()
    article.setdefault("published_revision", article["revision"])
    choice.store.commit(article)
    assert choice.ask(True)
    nearer = int((MORNING + timedelta(days=3)).timestamp())
    choice.store.commit(dict(choice.opened.article(), retention_until=nearer))
    assert choice.ask(True, TWO)
    assert choice.ends() == [{service, nearer}, {nearer}] and choice.saved() == (2, 2)
    mate = same_row(choice, choice.rows()[1][0]["sk"])
    assert choice.ask(True, mate) and choice.saved() == (3, 3)
    assert choice.ends() == [{nearer}] * 2
    for left, user in enumerate((ONE, TWO, mate)):
        assert not choice.ask(False, user)
        assert choice.saved() == (2 - left, 2 - left)
