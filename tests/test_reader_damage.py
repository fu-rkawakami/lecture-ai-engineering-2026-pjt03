"""The same damaged approvals, read through the daily service and the owner's manual run."""

import copy
import json
import logging
from datetime import date, datetime, timedelta

import pytest
from botocore.exceptions import EndpointConnectionError
from manual_case import begin, current
from test_early_operations import isolated as isolated
from test_manual_visibility import _build_release_article
from test_operations import call, mock_services, start, wake
from test_operations import env as env

from pjt03.adapters.dynamo import pack, unpack
from pjt03.common.clock import JST, millis
from pjt03.common.config import Hold
from pjt03.daily import desk as desk_module
from pjt03.daily.approval import article_seal
from pjt03.daily.desk import Desk, minute
from pjt03.operations import runtime, shared_run
from pjt03.reader.contract import ApiError

GOOD, BAD = "a" * 64, "b" * 64
DAY = date(2027, 2, 8)
SECRET = "架空の秘密の題名"


class Case:
    """Two published articles on one route. BAD can be rewritten behind the desk's back."""

    def __init__(self, base, desk, user):
        self.base, self.desk, self.user = base, desk, user
        self.key = pack(dict(pk=desk().store.partition("NEWS"), sk=BAD))
        self.saved = self.raw()

    def raw(self):
        store = self.base[0]
        return store.client.get_item(TableName=store.table, Key=self.key)["Item"]

    def damage(self, change):
        row = unpack(copy.deepcopy(self.saved))
        change(row)
        store = self.base[0]
        store.client.put_item(TableName=store.table, Item=pack(row))

    def records(self):
        store = self.base[0]
        items = store.client.scan(TableName=store.table)["Items"]
        return [i for i in items if i["pk"]["S"].endswith(("NEWS", "ISSUE", "DECISION"))]

    def get(self, path="", query=""):
        return call(self.base, "v1/news" + path, user=self.user, query=query)

    def post(self, path, body):
        return call(self.base, "v1/" + path, body, user=self.user)

    def refused(self, path, body=None, query=""):
        with pytest.raises(ApiError) as error:
            call(self.base, "v1/" + path, body, user=self.user, query=query)
        return error.value.status, error.value.code


def _rows(grant, day):
    yield dict(pk="NIGHT", sk=str(day), grant=grant, state="DONE")
    for key, title in ((GOOD, "正常な記事"), (BAD, SECRET)):
        row = _build_release_article(key, grant=grant, plan={}, title=title)
        del row["release"]  # A paper needs no source registration on either route.
        row.update(
            due=str(day),
            published_at=millis(minute(day - timedelta(days=1), 12)),
            approved_at=millis(minute(day - timedelta(days=1), 20)),
            review_until=millis(minute(day, 7, 15)) // 1000,
        )
        row["seal"] = article_seal(row)
        yield row


@pytest.fixture(params=["daily", "manual"])
def route(request, monkeypatch):
    base = request.getfixturevalue("env" if request.param == "daily" else "isolated")
    _, clock = base
    if request.param == "daily":
        mock_services(base, monkeypatch)
        start(base)
        clock.at = minute(DAY, 7)

        def desk():
            return Desk(*base, runtime.active(base[0], clock.now()))
    else:
        clock.at = datetime(2027, 2, 8, 10, tzinfo=JST)
        begin(base, monkeypatch, day=DAY)

        def desk():
            return Desk(*shared_run.session(current(base)))

    store = desk().store
    store.commit(*_rows(desk().permit.grant, DAY))
    if request.param == "manual":
        shared_run.move(current(base), minute(DAY, 7, 5))
    assert set(desk().publish()["ids"]) == {GOOD, BAD}
    case = Case(base, desk, "reader" if request.param == "daily" else "owner")
    case.name = request.param
    return case


DAMAGE = {
    "altered_title": (lambda r: r["item"].update(title=SECRET + "の改変"), None),
    "altered_facts": (lambda r: r["evidence"].update(facts=["改変"]), None),
    "other_edition": (lambda r: r.update(due="2027-02-09"), None),
    "no_seal": (lambda r: r.pop("seal"), None),
    "bad_supplement": (lambda r: r.update(supplement="x"), None),
    "no_facts": (lambda r: r["evidence"].pop("facts"), "KeyError"),
    "no_grant": (lambda r: r.pop("grant"), "KeyError"),
    "no_due": (lambda r: r.pop("due"), "KeyError"),
    "no_evidence": (lambda r: r.pop("evidence"), "KeyError"),
    "other_day": (lambda r: r.update(listed="2027-02-07"), None),
    "unreal_day": (lambda r: r.update(listed="2027-02-31"), None),
    "no_day": (lambda r: r.pop("listed"), None),
    "other_place": (lambda r: r.update(rank=3 - r["rank"]), None),
    "no_place": (lambda r: r.pop("rank"), None),
    "no_first_version": (lambda r: r.pop("published_revision"), None),
    "text_evidence": (lambda r: r.update(evidence=SECRET), "TypeError"),
}


@pytest.mark.parametrize("damage, error_type", DAMAGE.values(), ids=DAMAGE)
def test_only_the_damaged_article_disappears(route, caplog, damage, error_type):
    before = {item["entry_id"]: item for item in route.get()["items"]}
    assert set(before) == {GOOD, BAD}
    opened = route.get("/" + BAD)
    version = opened["article"]["entry_version"]
    like = dict(entry_version=version, interested=True)
    assert route.post(f"news/{BAD}/interest", like)["interested"]
    answers = f"practice/{opened['question']['question_id']}/answers"
    answer = dict(
        entry_id=BAD,
        entry_version=version,
        question_version=opened["question"]["question_version"],
        operation_id=opened["operation"]["operation_id"],
        choice=0,
        reason=0,
    )
    route.damage(damage)
    stored = route.records()

    page = route.get()
    assert page["items"] == [before[GOOD]] and page["total"] == page["today_count"] == 1
    assert page["status"] == "PUBLISHED"
    assert route.get(query="q=" + "正常な")["items"] == [before[GOOD]]
    assert route.get(query="q=" + SECRET)["items"] == []
    assert route.get("/" + GOOD)["article"] == before[GOOD]
    gone = (404, "UNAVAILABLE")
    assert route.refused("news/" + BAD) == gone
    assert route.refused(answers, answer) == gone
    interest = f"news/{BAD}/interest"
    assert route.refused(interest, query="entry_version=" + version) == gone
    for value in (True, False):
        assert route.refused(interest, like | dict(interested=value)) == gone
    with pytest.raises(Hold, match="UNAVAILABLE"):
        route.desk().answer(BAD, 1, 0, 0)
    assert route.records() == stored  # Reading never repairs or rewrites an approval.

    # One line per request, with a fixed reason and the edition day only.
    caplog.clear()
    with caplog.at_level(logging.INFO):
        route.get()
    (line,) = [r.getMessage() for r in caplog.records if r.name == "pjt03.common.diagnostics"]
    entry = json.loads(line)
    expected = dict(
        purpose="daily" if route.name == "daily" else "early",
        status="HELD",
        reason="REVISION_MISMATCH",
    )
    day = unpack(route.raw()).get("listed")  # As it is recorded.
    if day is not None:
        expected.update(target_day=day)
    if error_type:
        expected.update(error_type=error_type)
    assert entry.pop("timestamp") and entry == expected
    for private in (BAD, GOOD, SECRET, "改変", "facts", "evidence", "example.org", route.user):
        assert private not in caplog.text

    # The earlier choice and approval are intact once the original record is back.
    route.damage(lambda row: None)
    assert {i["entry_id"]: i for i in route.get()["items"]} == before
    assert call(route.base, "v1/" + interest, user=route.user, query="entry_version=" + version)[
        "interested"
    ]
    assert "correct" in route.post(answers, answer)


def test_publication_keeps_the_strict_rows(route):
    route.damage(DAMAGE["no_grant"][0])
    assert route.desk().listing()[0][0]["id"] == GOOD
    with pytest.raises(KeyError, match="grant"):
        route.desk().rows()


def test_an_intact_list_writes_no_log(route, caplog):
    with caplog.at_level(logging.INFO):
        assert route.get()["total"] == 2
        route.get("/" + BAD)
    assert "pjt03.common.diagnostics" not in [r.name for r in caplog.records]


def test_all_damaged_is_withheld_not_empty(route):
    """A day whose articles are all hidden must not look like a day without news."""
    for key in (GOOD, BAD):
        route.key = pack(dict(pk=route.desk().store.partition("NEWS"), sk=key))
        route.saved = route.raw()
        route.damage(lambda row: row["evidence"].pop("facts"))
    page = route.get()
    assert (page["status"], page["items"]) == ("WITHHELD", [])


@pytest.mark.parametrize(
    "error",
    [
        EndpointConnectionError(endpoint_url="https://example.org"),
        Hold("PERMISSION_CHANGED"),
        RuntimeError("未知"),
        AttributeError("未知"),
    ],
    ids=["connection", "permission", "unknown", "programming"],
)
@pytest.mark.parametrize("place", ["approval", "usable", "query"])
def test_other_failures_are_never_hidden(route, monkeypatch, caplog, error, place):
    def fail(*args, **kwargs):
        raise error

    desk = route.desk()
    if place == "approval":
        monkeypatch.setattr(desk_module, "is_approved", fail)
    elif place == "usable":
        monkeypatch.setattr(Desk, "_usable", fail)
    else:
        monkeypatch.setattr(type(desk.store), "query", fail)
    with caplog.at_level(logging.INFO), pytest.raises(type(error)) as raised:
        desk.listing()
    assert raised.value is error
    if place != "query":
        with pytest.raises(type(error)) as raised:
            desk.detail(GOOD)
        assert raised.value is error
    # The public reader answers with an error, never with an empty page.
    with pytest.raises(ApiError if type(error) is Hold else type(error)):
        route.get()
    assert not [r for r in caplog.records if r.name == "pjt03.common.diagnostics"]


@pytest.mark.parametrize("mark", ["paused", "revoked"])
def test_a_stop_is_an_error_with_damage_present(route, mark):
    route.damage(DAMAGE["no_facts"][0])
    desk = route.desk()
    binding = desk.store.get("SETUP", "READY")
    desk.store.commit(binding | {mark: True})
    for path in ("", "/" + GOOD, "/" + BAD):
        with pytest.raises((Hold, ApiError)):
            route.get(path)
    with pytest.raises((Hold, ApiError)):
        desk.listing()


def test_the_morning_monitor_still_reports_the_damage(env, monkeypatch):
    """A hidden article is a failed delivery, even though the rest stays readable."""
    store, clock = env
    mock_services(env, monkeypatch)
    start(env)
    clock.at = minute(DAY, 7)
    grant = runtime.active(store, clock.now()).grant
    store.commit(*_rows(grant, DAY))
    assert wake(env) == "PUBLISHED"
    row = store.get("NEWS", BAD)
    row["evidence"].pop("facts")
    store.commit(row)
    clock.at = minute(DAY, 7, 15)
    wake(env)
    monitor = store.get("MONITOR", str(DAY))
    assert monitor["state"] == "CHECK_REQUIRED" and monitor["reason"] and monitor["published"] == 1
