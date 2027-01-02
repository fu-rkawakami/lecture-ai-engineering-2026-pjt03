"""Once its stored text has ended, an article is gone for readers, with or without a question."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from test_answer_race import at_the_write, waits
from test_answer_race import opened as opened
from test_damaged_issue import act
from test_damaged_issue import issued as issued
from test_early_operations import isolated as isolated
from test_operations import call
from test_operations import env as env

from pjt03.reader.contract import ApiError

waits = waits  # A fixture of the answers.
GONE = (404, "UNAVAILABLE")
SECOND = timedelta(seconds=1)


class Shelf:
    """One article that is read, chosen and, where it has a question, answered."""

    def __init__(self, route, ledger, store, key, answers):
        self.manual = route != "daily"
        self.ledger, self.store, self.key, self.answers = ledger, store, key, answers
        self.clock, self.user = ledger[1], "owner" if self.manual else "fictional-reader-one"
        self.start = self.clock.at
        self.version = self.get("/" + key)["article"]["entry_version"]
        self.choose(True)

    def get(self, path="", **kwargs):
        return call(self.ledger, "v1/news" + path, user=self.user, **kwargs)

    def choose(self, value=None):
        path = f"/{self.key}/interest"
        if value is None:
            return self.get(path, query="entry_version=" + self.version)["interested"]
        return self.get(path, body=dict(entry_version=self.version, interested=value))["interested"]

    def steps(self):
        """Everything that a reader can ask of this one article."""
        yield lambda: self.get("/" + self.key)
        for value in (None, True, False, True):
            yield lambda value=value: self.choose(value)
        if self.answers:
            yield self.answers.answer
            yield self.answers.answer  # The same answer again.

    def listed(self):
        return self.key in [i["entry_id"] for i in self.get()["items"]]

    def board(self):
        """The number of the morning, the current one, and the readers who chose this article."""
        view = call(self.ledger, "admin/desk")
        (day,) = [d for d in view["insights"]["days"] if d["published"]]
        chosen = {i["entry_id"]: i["count"] for i in view["interests"]["articles"]}
        return day["published"], day["visible"], chosen.get(self.key)

    def shorten(self, field, end):
        ts = int(end.timestamp())
        row = self.store.get("NEWS", self.key)
        if getattr(self.store, "target", None) is not None and field == "retention_until":
            from pjt03.adapters.dynamo import pack
            from pjt03.daily.read_model import read_news_sk, read_pk

            news_pk = read_pk(self.store.target["ledger"], "NEWS")
            body_sk = read_news_sk(self.key, row["published_revision"], question=False)
            body = self.store.get(news_pk, body_sk)
            if body:
                self.store.client.put_item(
                    TableName=self.store.table,
                    Item=pack(dict(body, pk=news_pk, expires_at=ts, retention_until=ts)),
                )
        self.store.commit(dict(row, **{field: ts}))

    def text_shown(self):
        """Whether the operator's screen still holds any of this article's own text."""
        title = self.store.get("NEWS", self.key)["item"]["title"]
        return title in str(call(self.ledger, "admin/desk"))

    def refused(self, step):
        with pytest.raises(ApiError) as error:
            step()
        return error.value.status, error.value.code

    def hide(self):
        act(self.ledger, "hide", self.key, self.store.get("NEWS", self.key)["revision"])


@pytest.fixture(params=["manual", "pinned", "daily"])
def route(request):
    return request.param


@pytest.fixture(params=[True, False], ids=["question", "plain"])
def shelf(request, route, monkeypatch):
    source = SimpleNamespace(param=route, getfixturevalue=request.getfixturevalue)
    if request.param:
        page = opened.__wrapped__(source, monkeypatch)
        return Shelf(route, page.ledger, page.store, page.key, page)
    ledger, store, _, keys = issued.__wrapped__(source, monkeypatch)
    return Shelf(route, ledger, store, keys[0], None)


@pytest.mark.parametrize("after", [-1, 0, 1])
@pytest.mark.parametrize("field", ["retention_until", "expires_at"])
def test_an_article_is_gone_from_the_second_its_text_ends(shelf, field, after):
    published, visible, chosen = shelf.board()
    assert (visible, chosen) == (published, 1)
    end = shelf.start.replace(microsecond=0) + 90 * SECOND
    shelf.shorten(field, end)
    shelf.clock.at = end + after * SECOND
    # The `expires_at` of a manual run follows its simulated clock, and ends nothing.
    if after < 0 or (shelf.manual and field == "expires_at"):
        assert shelf.listed() and shelf.board() == (published, visible, 1)
        for step in shelf.steps():
            step()
        assert shelf.text_shown()
        shelf.hide()
        assert not shelf.listed() and shelf.board() == (published, visible - 1, None)
        return
    for step in shelf.steps():
        assert shelf.refused(step) == GONE
    assert not shelf.listed() and shelf.board() == (published, visible - 1, None)
    if shelf.manual:  # The run itself no longer has the row.
        assert not shelf.store.get("NEWS", shelf.key)
        return
    assert not shelf.text_shown()
    shelf.hide()
    assert not shelf.text_shown()
    assert shelf.store.get("NEWS", shelf.key)["state"] == "HIDDEN"
    assert shelf.board() == (published, visible - 1, None)


@pytest.mark.parametrize("moment", ["before", "sending"])
def test_the_text_may_end_while_the_article_is_returned(shelf, monkeypatch, moment):
    """Nothing is saved before the request is sent, and nothing is shown after it."""
    end = shelf.start.replace(microsecond=0) + 90 * SECOND
    shelf.shorten("retention_until", end)

    def views():
        return sum(r.get("views", 0) for r in shelf.store.query("STATS", ""))

    seen = views()
    page = SimpleNamespace(store=shelf.store, manual=shelf.manual)
    with monkeypatch.context() as patch:
        at_the_write(page, patch, moment, lambda: setattr(shelf.clock, "at", end))
        assert shelf.refused(lambda: shelf.get("/" + shelf.key)) == GONE
    assert views() == seen + (moment == "sending")


@pytest.mark.parametrize("route", ["daily"], indirect=True)
@pytest.mark.parametrize("value", ["x", True, 0])
def test_an_end_that_is_not_a_number_is_never_open(shelf, value):
    row = shelf.store.get("NEWS", shelf.key)
    shelf.store.commit(dict(row, retention_until=value))
    assert not shelf.listed() and shelf.refused(lambda: shelf.get("/" + shelf.key)) == GONE
    shelf.hide()


@pytest.mark.parametrize("route", ["daily"], indirect=True)
def test_an_operation_that_ends_alone_still_says_so(shelf):
    shelf.clock.at = shelf.start + timedelta(minutes=15)
    assert shelf.listed() and shelf.get("/" + shelf.key)
    if shelf.answers:
        assert shelf.refused(shelf.answers.answer) == (409, "OPERATION_EXPIRED")
