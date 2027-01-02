"""Readers see only what its own issue can prove, and the other articles stay."""

import logging
from datetime import UTC, datetime, timedelta

import pytest
from test_admin_openapi import contract as contract
from test_approval_target import A, B, decide, desk, minute, prepare, publish, save
from test_daily_cycle import MORNING
from test_damaged_issue import (
    SNAPSHOT,
    act,
    again,
    first,
    having,
    items,
    none,
    old,
    other_seal,
    remove,
    rewrite,
    signed,
    supplied,
    twice,
    without,
)
from test_damaged_issue import issued as issued
from test_damaged_issue import told as told
from test_early_operations import isolated as isolated
from test_manual_visibility import DUE_DAY
from test_operations import call, mock_services, start, wake
from test_operations import env as env

from pjt03.common.clock import millis
from pjt03.daily.desk import Desk
from pjt03.daily.publication import prepare_issue
from pjt03.daily.retention import expire, expire_news
from pjt03.daily.revision import edit
from pjt03.editorial.selection import Hold
from pjt03.operations import runtime
from pjt03.reader.contract import ApiError

OTHER = "0" * 64
FORMS = ("no_seals", "old", "signed")
GONE = (404, "UNAVAILABLE")


class Reader:
    def __init__(self, issued):
        self.ledger, self.store, self.day, self.keys = issued
        self.user = "owner" if len(self.keys) == 2 else "fictional-reader-one"
        self.pinned = getattr(self.store, "target", None) is not None
        self.saved = items(self.store)
        if self.pinned:
            from pjt03.daily.read_model import read_pk

            self.issue_pk = read_pk(self.store.target["ledger"], "ISSUE")
            self.news_pk = read_pk(self.store.target["ledger"], "NEWS")
            self.first_revs = {
                key: self.store.get("NEWS", key)["published_revision"] for key in self.keys
            }
        else:
            self.issue_pk = "ISSUE"
            self.news_pk = "NEWS"
            self.first_revs = {}

    def _read_news_sk(self, key):
        from pjt03.daily.read_model import read_news_sk

        return read_news_sk(key, self.first_revs[key], question=False)

    def rewrite_read_issue(self, change, *, clear_first_revs=False):
        if not self.pinned:
            return
        from pjt03.adapters.dynamo import pack

        ri = self.store.get(self.issue_pk, self.day)
        damaged = change(ri)
        if clear_first_revs:
            damaged = damaged | dict(first_revisions=[])
        self.store.client.put_item(
            TableName=self.store.table, Item=pack(damaged | dict(pk=self.issue_pk))
        )

    def rewrite_read_news(self, key, change):
        if not self.pinned:
            return
        from pjt03.adapters.dynamo import pack

        sk = self._read_news_sk(key)
        body = self.store.get(self.news_pk, sk)
        if not body:
            return
        # Map SIM#NEWS fields (published_revision, state) onto READ#NEWS equivalents when damaged.
        probe = change(
            dict(
                body,
                published_revision=body.get("first_revision"),
                state=body.get("item", {}).get("state"),
            )
        )
        damaged = dict(body)
        for field in ("listed", "rank", "grant", "seal"):
            if field in probe:
                damaged[field] = probe[field]
            else:
                damaged.pop(field, None)
        if "published_revision" not in probe:
            damaged.pop("first_revision", None)
        elif probe["published_revision"] != body.get("first_revision"):
            damaged["first_revision"] = probe["published_revision"]
        if "state" not in probe:
            damaged["item"] = {k: v for k, v in damaged["item"].items() if k != "state"}
        elif probe["state"] != body.get("item", {}).get("state"):
            damaged["item"] = dict(damaged["item"], state=probe["state"])
        self.store.client.put_item(
            TableName=self.store.table, Item=pack(damaged | dict(pk=self.news_pk))
        )

    def remove_read_issue(self):
        if self.pinned:
            from pjt03.adapters.dynamo import pack

            self.store.client.delete_item(
                TableName=self.store.table, Key=pack({"pk": self.issue_pk, "sk": self.day})
            )

    def remove_read_news(self, key):
        if self.pinned:
            from pjt03.adapters.dynamo import pack

            self.store.client.delete_item(
                TableName=self.store.table,
                Key=pack({"pk": self.news_pk, "sk": self._read_news_sk(key)}),
            )

    def get(self, path="", query=""):
        return call(self.ledger, "v1/news" + path, user=self.user, query=query)

    def refused(self, path, body=None, query=""):
        with pytest.raises(ApiError) as error:
            call(self.ledger, "v1/" + path, body, user=self.user, query=query)
        return error.value.status, error.value.code

    def page(self, query=""):
        page = self.get(query=query)
        assert page["total"] == page["today_count"] == len(page["items"])
        return page["status"], [i["entry_id"] for i in page["items"]], page["updated_at"]

    def opened(self):
        """Each list, each article and each choice agree."""
        status, shown, updated = self.page()
        # A search without a match says nothing about the day.
        assert self.page("q=zzzz") == (status, [], updated)
        for key in self.keys:
            if key in shown:
                version = self.get("/" + key)["article"]["entry_version"]
                query = "entry_version=" + version
                choice = call(self.ledger, f"v1/news/{key}/interest", user=self.user, query=query)
                assert choice["interested"] is False
            else:
                assert self.refused("news/" + key) == GONE
                for body in (None, dict(entry_version="0" * 64, interested=True)):
                    query = "" if body else "entry_version=" + "0" * 64
                    assert self.refused(f"news/{key}/interest", body, query) == GONE
        return status, shown, updated

    def begin(self, *, clear_first_revs=False, **damage):
        again(self.store, self.saved)
        for pk, change in damage.items():
            rewrite(self.store, pk, self.day if pk == "ISSUE" else self.keys[0], change)
            if pk == "ISSUE":
                self.rewrite_read_issue(change, clear_first_revs=clear_first_revs)
            else:
                self.rewrite_read_news(self.keys[0], change)

    def hide(self):
        for key in self.keys:
            act(self.ledger, "hide", key, self.store.get("NEWS", key)["revision"])


@pytest.fixture
def reader(issued):
    return Reader(issued)


def test_the_state_of_a_day_is_what_its_issue_can_prove(reader):
    _, keys, at = reader.opened()
    assert at and keys == reader.keys
    published, partial = ("PUBLISHED", keys, at), ("PARTIAL", keys, at)
    failed, pending = ("FAILED", [], at), ("PENDING", [], None)
    for damage, before, after in [
        *[
            (damage, published, "WITHHELD")
            for damage in (
                having(),
                without(SNAPSHOT),
                without(SNAPSHOT, "seals"),
                without("pending"),
            )
        ],
        *[
            (damage, partial, "FAILED")
            for damage in (
                having(partial=True),
                without("partial"),
                having(partial=0),
                having(cutoff="x"),
                having(**{SNAPSHOT: "x"}),
            )
        ],
        *[
            (damage, ("PARTIAL", keys, None), "FAILED")
            for damage in (without("at"), having(at="x"), having(at=True), having(at=10**18))
        ],
        *[
            (damage, ("PARTIAL", keys[1:], at) if keys[1:] else failed, "FAILED")
            for damage in (
                other_seal,
                first("ids", ""),
                first("seals", " "),
                first("seals", None),
                old(first("ids", 7)),
            )
        ],
        *[
            (damage, failed, "FAILED")
            for damage in (
                having(ids=[], seals=[]),
                *(none(form) for form in FORMS),
                having(ids=[]),
                having(ids=7),
                having(seals=7),
                without("ids"),
                without("seals"),
                without("ids", "pending"),
                without("ids", SNAPSHOT),
                twice,
                old(twice),
            )
        ],
        *[
            (damage, ("FAILED", [], None), "FAILED")
            for damage in (
                without("grant"),
                without("grant", SNAPSHOT),
                having(grant=7),
                having(grant=""),
                signed(" "),
            )
        ],
        *[
            (damage, pending, "PENDING")
            for damage in (
                having(grant=OTHER),
                having(grant=OTHER, partial=True),
                old(having(grant=OTHER)),
            )
        ],
    ]:
        reader.begin(ISSUE=damage)
        if reader.pinned:
            # Stage 4: READ#ISSUE is strictly validated; only intact and partial=True are valid.
            ri_orig = {
                k: v
                for k, v in (
                    again(reader.store, reader.saved)
                    or reader.store.get(reader.issue_pk, reader.day)
                ).items()
            }
            reader.begin(ISSUE=damage)
            ri_cur = reader.store.get(reader.issue_pk, reader.day)
            if type(ri_cur.get("partial")) is bool and ri_cur == ri_orig:
                exp_before, exp_after = published, ("WITHHELD", [], at)
            elif (
                type(ri_cur.get("partial")) is bool
                and ri_cur["partial"] is True
                and ri_cur == (ri_orig | dict(partial=True))
            ):
                exp_before, exp_after = partial, ("FAILED", [], at)
            else:
                exp_before, exp_after = ("FAILED", [], None), ("FAILED", [], None)
            assert reader.opened() == exp_before
            reader.hide()
            assert reader.opened() == exp_after
            continue
        assert reader.opened() == before
        reader.hide()
        assert reader.opened() == (after, [], before[2])


@pytest.mark.parametrize("form", FORMS)
def test_a_day_is_called_empty_only_if_no_article_was_published(reader, form):
    at = reader.opened()[2]
    for change, state in [
        (having(), "FAILED"),
        (having(state="HIDDEN"), "FAILED"),
        (having(listed="2026-12-01"), "EMPTY"),
        (having(archived_at=1), "FAILED"),
        (having(listed="2026-12-01", archived_at=1), "EMPTY"),
        (having(grant=OTHER), "EMPTY"),
        (lambda row: without("listed", "rank")(row) | dict(state="HIDDEN"), "EMPTY"),
    ]:
        reader.begin(ISSUE=none(form), clear_first_revs=form == "signed")
        for key in reader.keys:
            rewrite(reader.store, "NEWS", key, change)
            reader.rewrite_read_news(key, change)
        if reader.pinned and form != "signed":
            expected = ("FAILED", [], None)
        else:
            expected = (state, [], at)
        assert reader.page() == expected == reader.page("q=zzzz")


@pytest.mark.parametrize(
    "damage",
    [
        *[having(listed=v) for v in ("2027-12-01", "2027-02-31", "20270208", 7)],
        *[having(rank=v) for v in (True, "1", 0, -1, 9)],
        *[having(published_revision=v) for v in (True, "x", 0, 99)],
        *[without(k) for k in ("listed", "rank", "published_revision", "state")],
    ],
)
def test_only_the_article_that_its_issue_does_not_name_disappears(reader, damage):
    _, (_, *rest), at = reader.opened()
    reader.begin(NEWS=damage)
    assert reader.opened() == ("PUBLISHED" if rest else "WITHHELD", rest, at)


@pytest.mark.parametrize("form", FORMS)
def test_a_day_without_articles_needs_to_know_what_was_waiting(reader, told, contract, form):
    at = reader.opened()[2]
    for change, state in [
        (having(), "EMPTY"),
        (having(pending=2), "WITHHELD"),
        *[(having(pending=v), "FAILED") for v in (None, -1, True, "x")],
        (without("pending"), "FAILED"),
        (without("partial"), "FAILED"),
        *[(having(partial=v), "FAILED") for v in (True, 0, None, "x")],
    ]:
        reader.begin(
            ISSUE=lambda issue, change=change: change(none(form)(issue)),
            clear_first_revs=form == "signed",
        )
        for key in reader.keys:
            remove(reader.store, "NEWS", key)
            reader.remove_read_news(key)
        expected_state = "FAILED" if reader.pinned and form != "signed" else state
        ri_cur = reader.store.get(reader.issue_pk, reader.day) if reader.pinned else {}
        valid_partial_empty = (
            reader.pinned
            and form == "signed"
            and type(ri_cur.get("pending")) is int
            and ri_cur["pending"] >= 0
            and ri_cur.get("partial") is True
        )
        expected_at = (
            None if reader.pinned and expected_state == "FAILED" and not valid_partial_empty else at
        )
        assert reader.page() == (expected_state, [], expected_at) == reader.page("q=zzzz")
        view = call(reader.ledger, "admin/desk")
        contract.validate(view)
        (day,) = [d for d in view["insights"]["days"] if d["day"] == reader.day]
        known = change({"pending": 0, "partial": False})
        sure = type(known.get("pending")) is int and known["pending"] >= 0
        sure = sure and type(known.get("partial")) is bool
        # The number is sure all the same. Only the reason and the whole morning are not.
        assert day["published"] == 0 and ("zero_reason" in day) == sure
        intact = "OK" if form == "signed" else None
        assert day["publication_integrity"] == (intact if sure else "UNKNOWN")
        approved = 0 if form == "signed" else None
        assert day["approved_at_cutoff"] == day["publishable_at_release"] == approved
        assert supplied(reader.store, reader.day) == (0, True)
        words = {"EMPTY": "本日の新着なし", "WITHHELD": "本日の掲載は見送り"}
        words = words.get(expected_state, "本日の更新は未完了です")
        assert told[-1].split("\u3000")[0] == words


def test_articles_known_to_be_missing_stay_so_without_the_rest(reader):
    """What was waiting cannot be told either. That never makes the warning a weaker one."""
    for change in (having(), without("pending"), without("partial"), having(partial=True)):
        reader.begin(ISSUE=lambda issue, change=change: change(having(ids=[], seals=[])(issue)))
        for key in reader.keys:
            remove(reader.store, "NEWS", key)
            reader.remove_read_news(key)
        days = call(reader.ledger, "admin/desk")["insights"]["days"]
        (day,) = [d for d in days if d["day"] == reader.day]
        assert (day["published"], day["publication_integrity"]) == (0, "MISSING")
        assert day["approved_at_cutoff"] == len(reader.keys) and "zero_reason" not in day
        assert reader.page()[:2] == ("FAILED", [])


@pytest.mark.parametrize("state", [without("state"), having(state=" "), having(state=7)])
def test_an_article_without_a_state_is_left_out_and_reported_once(reader, caplog, state):
    """No state is made up. The other article is read, counted and hidden as before."""
    _, (bad, *rest), at = reader.opened()
    reader.begin(NEWS=state)
    row = reader.store.get("NEWS", bad)

    def reports(path, user):
        caplog.clear()
        with caplog.at_level(logging.INFO):
            view = call(reader.ledger, path, user=user)
        assert bad not in caplog.text and row["item"]["title"] not in caplog.text
        return view, sum(r.name == "pjt03.common.diagnostics" for r in caplog.records)

    assert reader.opened() == ("PUBLISHED" if rest else "WITHHELD", rest, at)
    assert reports("v1/news", reader.user)[1] == 1
    for key in rest:
        assert reports("v1/news/" + key, reader.user)[1] == 0
    view, number = reports("admin/desk", "owner")
    assert number == 1 and bad not in [a["id"] for a in view["articles"]]
    (day,) = [d for d in view["insights"]["days"] if d["day"] == reader.day]
    assert (day["published"], day["visible"]) == (len(reader.keys), len(rest))
    for action in ("hide", "approve", "reject"):
        with pytest.raises(Hold, match="REVISION_MISMATCH"):
            act(reader.ledger, action, bad, row["revision"])
    assert reader.store.get("NEWS", bad) == row
    for key in rest:
        act(reader.ledger, "hide", key, reader.store.get("NEWS", key)["revision"])
    assert reader.opened() == ("WITHHELD", [], at)
    # It was listed on that day. So an issue without articles is not believed.
    rewrite(reader.store, "ISSUE", reader.day, none("signed"))
    reader.rewrite_read_issue(none("signed"), clear_first_revs=True)
    assert reader.page() == ("FAILED", [], at)


@pytest.mark.parametrize("damaged", [1, 2])
def test_a_draft_without_a_state_still_waits_when_the_issue_is_made(isolated, monkeypatch, damaged):
    """The morning goes on without it, and is never called one without news."""
    prepare(isolated, monkeypatch)
    store = desk(isolated).store
    for key in (A, B)[-damaged:]:
        rewrite(store, "NEWS", key, without("state"))
    if damaged == 1:
        decide(isolated, key=A)
    issue = publish(isolated)
    assert (issue["ids"], issue["pending"]) == ([A][: 2 - damaged], damaged)
    page = call(isolated, "v1/news", user="owner")
    assert page["status"] == ("PUBLISHED" if damaged == 1 else "WITHHELD")


@pytest.mark.parametrize(
    "change,pending",
    [
        ({}, 1),
        (dict(listed="2026-12-01", rank=1), 0),
        (dict(archived_at=1), 0),
        (dict(grant=OTHER), 0),
        (dict(due=str(DUE_DAY + timedelta(days=1))), 0),
        (dict(due=str(DUE_DAY - timedelta(days=2)), carry_until=1), 0),
        (dict(published_at=millis(minute(DUE_DAY, 8))), 0),
        (dict(deadline=millis(minute(DUE_DAY, 7))), 0),
        (dict(deadline=millis(minute(DUE_DAY, 8))), 1),
        (dict(retention_until=1), 0),
        (dict(release=None), 1),
    ],
)
def test_without_a_state_only_a_draft_for_this_morning_waits(
    isolated, monkeypatch, change, pending
):
    """One that was published, put away, or may not be used by now is no news of today."""
    prepare(isolated, monkeypatch)
    store = desk(isolated).store
    remove(store, "NEWS", B)
    save(store, without("state")(store.get("NEWS", A)) | change)
    before = store.get("NEWS", A)
    issue = publish(isolated)
    assert (issue["ids"], issue["pending"]) == ([], pending)
    assert store.get("NEWS", A) == before
    status = call(isolated, "v1/news", user="owner")["status"]
    # It was listed another day, so that says nothing about this one.
    assert status == ("WITHHELD" if pending else "EMPTY")


@pytest.mark.parametrize("lost", ["state", "grant"])
def test_the_permission_still_decides_without_a_state_or_grant(isolated, monkeypatch, lost):
    """Of its source, and of everything."""
    prepare(isolated, monkeypatch)
    store = desk(isolated).store
    remove(store, "NEWS", B)
    row = without(lost)(store.get("NEWS", A))
    row["release"]["rights"]["approval"] = OTHER
    save(store, row)
    issue = publish(isolated)
    assert (issue["pending"], issue["partial"]) == (0, False)


@pytest.mark.parametrize("lost", ["state", "grant"])
def test_everything_still_stops_without_its_own_permission(env, monkeypatch, lost):
    mock_services(env, monkeypatch)
    start(env)
    assert wake(env) == "DONE"
    store, clock = env
    (draft,) = call(env, "admin/desk")["articles"]
    rewrite(store, "NEWS", draft["id"], without(lost))
    clock.at = MORNING
    whole = Desk(*env, runtime.active(store, clock.now()))
    rewrite(store, "SETUP", "READY", having(revoked=True))
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        whole.publish()
    assert not store.get("ISSUE", str(MORNING.date()))


def test_the_end_of_a_draft_without_a_state_is_looked_at_again_before_the_write(
    isolated, monkeypatch
):
    prepare(isolated, monkeypatch)
    row, now = desk(isolated).store.get("NEWS", A), minute(DUE_DAY, 7)
    end = millis(now) + 1
    row = without("state")(row) | dict(deadline=end)
    issue, changes = prepare_issue([row], {}, now, row["grant"])
    assert (issue["pending"], issue["_recheck_at"], changes) == (1, end, [])
    later = now + timedelta(milliseconds=1)
    assert prepare_issue([row], {}, later, row["grant"])[0]["pending"] == 0


DAMAGED = [without("state"), having(state=" "), having(state=7)]


@pytest.mark.parametrize("state", DAMAGED)
def test_the_usual_morning_goes_on_without_a_draft_of_no_state(env, monkeypatch, state):
    mock_services(env, monkeypatch)
    start(env)
    assert wake(env) == "DONE"
    store, clock = env
    (draft,) = call(env, "admin/desk")["articles"]
    rewrite(store, "NEWS", draft["id"], state)
    before = store.get("NEWS", draft["id"])
    clock.at = MORNING
    assert wake(env) == "NO_PUBLICATION"
    issue = store.get("ISSUE", str(MORNING.date()))
    assert (issue["ids"], issue["pending"]) == ([], 1)
    assert store.get("NEWS", draft["id"]) == before
    assert call(env, "v1/news", user="fictional-reader-one")["status"] == "WITHHELD"


@pytest.mark.parametrize("state", DAMAGED)
@pytest.mark.parametrize("clear", [expire, expire_news])
def test_the_text_of_a_draft_without_a_state_ends_with_the_others(env, monkeypatch, state, clear):
    """At its own end, not before, and without giving it a state."""
    mock_services(env, monkeypatch)
    start(env)
    assert wake(env) == "DONE"
    store = env[0]
    (row,) = store.query("NEWS", "")
    (bad, held, later) = (row["sk"], "1" * 64, "2" * 64)
    end = row["review_until"]
    copy = {k: v for k, v in row.items() if k != "revision"} | dict(state="HELD")
    store.commit(copy | dict(sk=held, revision=0))
    store.commit(copy | dict(sk=later, revision=0, review_until=end + 1))
    rewrite(store, "NEWS", bad, state)

    def rows():
        return {r["sk"]: r for r in store.query("NEWS", "")}

    def cleared(at):
        before = rows()
        clear(store, datetime.fromtimestamp(at, UTC))
        after = rows()
        assert after.keys() == before.keys() == {bad, held, later}
        return {key for key in after if after[key] != before[key]}

    before = rows()
    assert before[bad]["evidence"]["facts"]
    assert cleared(end - 1) == set()
    assert cleared(end) == {bad, held}
    after = rows()
    for key in (bad, held):
        assert after[key]["evidence"]["facts"] == [] and after[key]["retired_hash"]
    assert (after[held]["state"], after[held]["expired"]) == ("REJECTED", True)
    assert "expired" not in after[bad]
    assert {k: v for k, v in after[bad].items() if k == "state"} == {
        k: v for k, v in before[bad].items() if k == "state"
    }
    assert cleared(end) == set()
    assert cleared(end + 1) == {later}


def test_an_article_from_before_its_version_was_recorded_stays_open(reader):
    """Only an issue as it was saved then. A later one always recorded it."""
    _, keys, at = reader.opened()
    unrecorded = without("published_revision")
    for form in (without(SNAPSHOT), without(SNAPSHOT, "seals")):
        reader.begin(ISSUE=form, NEWS=unrecorded)
        if reader.pinned:
            # Stage 4 READ#ISSUE requires snapshot + seals + first_revisions (fail-closed).
            assert reader.opened() == ("FAILED", [], None)
        else:
            assert reader.opened() == ("PUBLISHED", keys, at)


def test_an_article_that_is_named_twice_is_not_told_from_the_others(reader):
    """Only what the issue names once can be open."""
    _, keys, at = reader.opened()

    def more(issue):
        extra = {k: [*issue[k], issue[k][0]] for k in ("ids", "seals")}
        if "first_revisions" in issue:
            extra["first_revisions"] = [*issue["first_revisions"], issue["first_revisions"][0]]
        return issue | extra

    reader.begin(ISSUE=more)
    if reader.pinned:
        assert reader.opened() == ("FAILED", [], None)
    else:
        assert reader.opened() == ("PARTIAL" if keys[1:] else "FAILED", keys[1:], at)


def test_the_issue_decides_before_its_articles(reader):
    """Both are damaged. What is left of the day is never called complete."""
    _, (_, *rest), at = reader.opened()
    unreal = having(listed="2027-02-31")
    reader.begin(ISSUE=having(cutoff="x"), NEWS=unreal)
    if reader.pinned:
        assert reader.opened() == ("FAILED", [], None)
    else:
        assert reader.opened() == ("PARTIAL" if rest else "FAILED", rest, at)
    reader.begin(ISSUE=having(ids=[], seals=[]), NEWS=unreal)
    assert reader.opened() == ("FAILED", [], None if reader.pinned else at)


def test_an_unreal_issue_day_stops_neither_reader_nor_board(reader, contract):
    """An issue and article sharing an impossible date disappear without failing any view."""
    bad, *rest = reader.keys
    for bad_day in ("2027-02-31", "20270208"):
        for form in (having(), old(having()), without(SNAPSHOT, "seals")):
            reader.begin(ISSUE=form)
            if reader.pinned and form != having():
                # Keep today's valid READ#ISSUE intact so `rest` stays readable while fake bad_day is tested.
                reader.begin()
            issue = reader.store.get("ISSUE", reader.day)
            fake = {k: v for k, v in issue.items() if k != "revision"} | dict(sk=bad_day)
            reader.store.commit(fake)
            if reader.pinned:
                from pjt03.adapters.dynamo import pack

                ri = reader.store.get(reader.issue_pk, reader.day)
                reader.store.client.put_item(
                    TableName=reader.store.table,
                    Item=pack(dict(ri, pk=reader.issue_pk, sk=bad_day)),
                )
            if not rest:
                remove(reader.store, "ISSUE", reader.day)
                reader.remove_read_issue()
            rewrite(reader.store, "NEWS", bad, having(listed=bad_day))
            reader.rewrite_read_news(bad, having(listed=bad_day))
            page = reader.get()
            assert [i["entry_id"] for i in page["items"]] == rest
            assert reader.refused("news/" + bad) == GONE
            for key in rest:
                assert reader.get("/" + key)["article"]["entry_id"] == key
            view = call(reader.ledger, "admin/desk")
            contract.validate(view)


def test_a_missing_issue_fails_when_todays_article_was_published(reader, told, contract):
    """No saved issue for today fails when today's own article exists, and stays PENDING else."""
    for change in (having(), having(state="HIDDEN"), without("state")):
        reader.begin()
        remove(reader.store, "ISSUE", reader.day)
        reader.remove_read_issue()
        for key in reader.keys:
            rewrite(reader.store, "NEWS", key, change)
            reader.rewrite_read_news(key, change)
        assert reader.page() == ("FAILED", [], None) == reader.page("q=zzzz")
        assert told[-1] == "本日の更新は未完了です"
        for key in reader.keys:
            assert reader.refused("news/" + key) == GONE
        view = call(reader.ledger, "admin/desk")
        contract.validate(view)
        (row,) = [d for d in view["insights"]["days"] if d["day"] == reader.day]
        assert (row["published"], row["publication_integrity"], row["visible"]) == (
            None,
            "UNKNOWN",
            0,
        )
        assert "zero_reason" not in row

    for change in (
        None,
        having(grant=OTHER),
        having(listed="2026-12-01"),
        lambda r: without("listed", "rank")(r) | dict(state="APPROVED"),
    ):
        reader.begin()
        remove(reader.store, "ISSUE", reader.day)
        reader.remove_read_issue()
        for key in reader.keys:
            if change:
                rewrite(reader.store, "NEWS", key, change)
                reader.rewrite_read_news(key, change)
            else:
                remove(reader.store, "NEWS", key)
                reader.remove_read_news(key)
        assert reader.page() == ("PENDING", [], None) == reader.page("q=zzzz")
        assert told[-1] == "本日の更新待ち"
        view = call(reader.ledger, "admin/desk")
        contract.validate(view)
        (row,) = [d for d in view["insights"]["days"] if d["day"] == reader.day]
        assert (row["published"], row["publication_integrity"], row["visible"]) == (
            None,
            None,
            None,
        )

    # A valid issue of another grant stays PENDING on manual/daily; strict READ#ISSUE fails closed on pinned.
    reader.begin(ISSUE=having(grant=OTHER))
    if reader.pinned:
        assert reader.page() == ("FAILED", [], None)
        assert told[-1] == "本日の更新は未完了です"
    else:
        assert reader.page() == ("PENDING", [], None)
        assert told[-1] == "本日の更新待ち"
    (row,) = [
        d for d in call(reader.ledger, "admin/desk")["insights"]["days"] if d["day"] == reader.day
    ]
    assert (row["published"], row["publication_integrity"], row["visible"]) == (None, None, None)


def test_listing_recovers_from_a_publish_race_without_extra_reads_otherwise(
    reader, monkeypatch, caplog
):
    """Re-check today's issue once only when the issue was absent while today's article existed."""
    import logging

    st = reader.store
    _, keys, at = reader.opened()
    whole_get, whole_query = type(st).get, type(st).query
    issue_gets = []
    hide_first = [False]
    tracked_issue_pk = reader.issue_pk

    def tracked_get(self, pk, sk):
        if pk == tracked_issue_pk and sk == reader.day:
            issue_gets.append(1)
        return whole_get(self, pk, sk)

    def racing_query(self, pk, prefix=""):
        rows = list(whole_query(self, pk, prefix))
        if pk == tracked_issue_pk and hide_first[0]:
            hide_first[0] = False
            rows = [r for r in rows if r["sk"] != reader.day]
        return iter(rows)

    monkeypatch.setattr(type(st), "get", tracked_get)
    monkeypatch.setattr(type(st), "query", racing_query)

    # Normal day with an issue: zero extra GetItem calls inside Desk.listing().
    d = (
        desk(reader.ledger)
        if len(keys) == 2
        else Desk(st, reader.ledger[1], runtime.active(st, reader.ledger[1].now()))
    )
    d.listing()
    assert issue_gets == []

    # Normal pending morning (no issue, no articles): zero extra GetItem calls.
    remove(st, "ISSUE", reader.day)
    reader.remove_read_issue()
    for key in keys:
        remove(st, "NEWS", key)
        reader.remove_read_news(key)
    assert reader.page() == ("PENDING", [], None)
    assert issue_gets == []

    # Race: issue published between ISSUE query and NEWS query recovers in one re-read,
    # with zero spurious anonymous diagnostic logs.
    reader.begin()
    hide_first[0] = True
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="pjt03.common.diagnostics"):
        page = reader.get()
    assert [r for r in caplog.records if r.name == "pjt03.common.diagnostics"] == []
    assert (page["status"], [i["entry_id"] for i in page["items"]], page["updated_at"]) == (
        "PUBLISHED",
        keys,
        at,
    )
    assert (page["issue_day"], page["today_count"]) == (reader.day, len(keys))
    # One GetItem in listing() to confirm the race (+ per-item detail reads on SIM#ISSUE).
    expected_gets = 1 if reader.pinned else 1 + len(keys)
    assert len(issue_gets) == expected_gets

    # Genuinely missing issue: one GetItem check, FAILED without looping.
    issue_gets.clear()
    remove(st, "ISSUE", reader.day)
    reader.remove_read_issue()
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="pjt03.common.diagnostics"):
        assert reader.page() == ("FAILED", [], None)
    if not reader.pinned:
        assert len([r for r in caplog.records if r.name == "pjt03.common.diagnostics"]) == len(keys)
    assert len(issue_gets) == 1


def test_issue_order_leaves_out_articles_of_other_or_unclear_grants(reader):
    """Only articles of the active grant enter issue_order (NEWS fallback on manual/daily; READ#ISSUE on pinned)."""
    d = (
        desk(reader.ledger)
        if len(reader.keys) == 2
        else Desk(
            reader.store,
            reader.ledger[1],
            runtime.active(reader.store, reader.ledger[1].now()),
        )
    )
    if reader.pinned:
        from pjt03.adapters.dynamo import pack
        from pjt03.daily.publication import _snapshot_digest, _version_token

        base_ri = reader.store.get(reader.issue_pk, reader.day)
        key0, seal0, rev0 = base_ri["ids"][0], base_ri["seals"][0], base_ri["first_revisions"][0]
        tok = _version_token(base_ri["grant"], "2026-12-01", key0, seal0)
        snap = {
            "version": 2,
            "approved_at_cutoff": 1,
            "publishable_at_release": 1,
            "publication_limit": None,
            "expected": [tok],
            "approved": [tok],
        }
        snap["digest"] = _snapshot_digest(base_ri["grant"], "2026-12-01", base_ri["cutoff"], snap)
        valid_past = dict(
            base_ri,
            sk="2026-12-01",
            ids=[key0],
            seals=[seal0],
            first_revisions=[rev0],
            publication_snapshot=snap,
        )
        for change, present in (
            (having(), True),
            (having(grant=OTHER), False),
            (without("grant"), False),
        ):
            reader.begin()
            reader.remove_read_issue()
            reader.store.client.put_item(
                TableName=reader.store.table,
                Item=pack(change(valid_past) | dict(pk=reader.issue_pk)),
            )
            assert (key0 in d.issue_order().get("2026-12-01", [])) is present
        return

    def drop_first(issue):
        return issue | dict(ids=issue["ids"][1:], seals=issue["seals"][1:])

    for change, present in (
        (having(listed="2026-12-01"), True),
        (having(grant=OTHER, listed="2026-12-01"), False),
        (lambda r: without("grant")(r) | dict(listed="2026-12-01"), False),
    ):
        reader.begin(ISSUE=drop_first)
        rewrite(reader.store, "NEWS", reader.keys[0], change)
        assert (reader.keys[0] in d.issue_order().get("2026-12-01", [])) is present


def test_midnight_crossing_keeps_issue_day_and_status_aligned(env, monkeypatch):
    """DailyShelf.news reuses the day judged by Desk.listing, even across midnight."""
    store, clock = env
    mock_services(env, monkeypatch)
    start(env)
    assert wake(env) == "DONE"
    (draft,) = call(env, "admin/desk")["articles"]
    act(env, "approve", draft["id"], draft["version"])
    clock.at = MORNING
    assert wake(env) == "PUBLISHED"

    clock.at = MORNING.replace(hour=23, minute=59)
    whole_listing = Desk.listing

    def cross_midnight(self, *args, **kwargs):
        result = whole_listing(self, *args, **kwargs)
        clock.at = MORNING.replace(hour=0) + timedelta(days=1)
        return result

    monkeypatch.setattr(Desk, "listing", cross_midnight)
    page = call(env, "v1/news", user="fictional-reader-one")
    assert (page["status"], page["total"], page["issue_day"], page["today_count"]) == (
        "PUBLISHED",
        1,
        str(MORNING.date()),
        1,
    )
    assert page["updated_at"].startswith(str(MORNING.date()))

    # Also when a race retry crosses midnight, edition day and returned items stay aligned.
    monkeypatch.setattr(Desk, "listing", whole_listing)
    clock.at = MORNING.replace(hour=23, minute=59)
    whole_query = type(store).query
    raced = [False]

    def race_over_midnight(self, pk, prefix=""):
        rows = list(whole_query(self, pk, prefix))
        if pk == "ISSUE" and not raced[0]:
            raced[0] = True
            clock.at = MORNING.replace(hour=0) + timedelta(days=1)
            return iter([r for r in rows if r["sk"] != str(MORNING.date())])
        return iter(rows)

    monkeypatch.setattr(type(store), "query", race_over_midnight)
    page = call(env, "v1/news", user="fictional-reader-one")
    assert (page["status"], page["total"], page["issue_day"], page["today_count"]) == (
        "PENDING",
        1,
        str(MORNING.date() + timedelta(days=1)),
        0,
    )
    assert page["updated_at"] is None


def test_daily_row_end_blocks_forward_actions_without_blocking_usual_or_cleanup(env, monkeypatch):
    """Daily articles without stored ends stay usable; expired row ends block only forward steps."""
    store, clock = env
    mock_services(env, monkeypatch)
    start(env)
    assert wake(env) == "DONE"
    (draft,) = call(env, "admin/desk")["articles"]
    key = draft["id"]
    row = store.get("NEWS", key)
    assert "retention_until" not in row and "expires_at" not in row
    ready_saved = items(store)
    ready_at = clock.now()

    def active_desk():
        return Desk(store, clock, runtime.active(store, clock.now()))

    # Usual daily article (neither retention_until nor expires_at) remains fully usable.
    quiz_values = {k: v for k, v in row["item"]["question"].items() if k != "topic"}
    edit(
        active_desk(),
        key,
        row["revision"],
        "question",
        dict(quiz_values, situation="架空の状況を少しだけ変えた確認です。"),
        "架空の修正",
    )
    act(env, "approve", key, store.get("NEWS", key)["revision"])
    clock.at = MORNING
    assert wake(env) == "PUBLISHED"
    clock.at = MORNING + timedelta(minutes=5)
    act(env, "approve_question", key, store.get("NEWS", key)["revision"])
    assert call(env, "v1/news", user="fictional-reader-one")["total"] == 1
    assert call(env, "v1/news/" + key, user="fictional-reader-one")["article"]["entry_id"] == key
    act(env, "hide", key, store.get("NEWS", key)["revision"])
    assert store.get("NEWS", key)["state"] == "HIDDEN"

    for field in ("retention_until", "expires_at"):
        # 1. Expired READY draft: approve / approve_both / rewrite / edit are refused;
        #    reject and scheduled cleanup (expire / expire_news) still succeed.
        again(store, ready_saved)
        clock.at = ready_at
        expired_end = int(clock.now().timestamp())
        rewrite(store, "NEWS", key, having(**{field: expired_end}))
        before = store.get("NEWS", key)
        for action in ("approve", "approve_both", "rewrite"):
            with pytest.raises(Hold, match="PERMISSION_CHANGED"):
                act(env, action, key, before["revision"])
            assert store.get("NEWS", key) == before
        assert not active_desk().can_return(before)
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            edit(
                active_desk(),
                key,
                before["revision"],
                "question",
                dict(quiz_values, situation="期限切れ後の編集"),
                "架空の修正",
            )
        assert store.get("NEWS", key) == before
        # Reject is not blocked.
        act(env, "reject", key, before["revision"])
        assert store.get("NEWS", key)["state"] == "REJECTED"
        # Nightly / morning evidence cleanup is not blocked.
        for clear in (expire, expire_news):
            again(store, ready_saved)
            clock.at = ready_at
            rewrite(store, "NEWS", key, having(**{field: expired_end}))
            review_end = store.get("NEWS", key)["review_until"]
            assert clear(store, datetime.fromtimestamp(review_end, UTC)) >= 1
            cleaned = store.get("NEWS", key)
            assert cleaned["evidence"]["facts"] == [] and cleaned["retired_hash"]
            assert (cleaned["state"], cleaned["expired"]) == ("REJECTED", True)

        # 2. APPROVED draft expired by morning: morning publication skips it (no CHECK_REQUIRED),
        #    and hide still succeeds.
        again(store, ready_saved)
        clock.at = ready_at
        act(env, "approve", key, store.get("NEWS", key)["revision"])
        clock.at = MORNING
        rewrite(store, "NEWS", key, having(**{field: int(MORNING.timestamp())}))
        assert wake(env) == "NO_PUBLICATION"
        issue = store.get("ISSUE", str(MORNING.date()))
        assert issue["ids"] == [] and store.get("NEWS", key)["state"] == "APPROVED"
        act(env, "hide", key, store.get("NEWS", key)["revision"])
        assert store.get("NEWS", key)["state"] == "HIDDEN"

        # 3. PUBLISHED article: expired row blocks approve_question & reader access, but allows hide;
        #    an end before tomorrow 07:00 also blocks scheduling a question for tomorrow.
        again(store, ready_saved)
        clock.at = ready_at
        act(env, "approve", key, store.get("NEWS", key)["revision"])
        clock.at = MORNING
        assert wake(env) == "PUBLISHED"
        clock.at = MORNING + timedelta(minutes=5)
        published_saved = items(store)

        rewrite(store, "NEWS", key, having(**{field: int(clock.now().timestamp())}))
        before_pub = store.get("NEWS", key)
        assert call(env, "v1/news", user="fictional-reader-one")["items"] == []
        with pytest.raises(ApiError) as denied:
            call(env, "v1/news/" + key, user="fictional-reader-one")
        assert denied.value.status == 404
        assert call(env, "admin/desk")["articles"] == []
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            act(env, "approve_question", key, before_pub["revision"])
        assert "question_approval" not in store.get("NEWS", key)
        act(env, "hide", key, before_pub["revision"])
        assert store.get("NEWS", key)["state"] == "HIDDEN"

        # Still readable today, but expired before tomorrow 07:00 -> cannot schedule question.
        again(store, published_saved)
        tomorrow = MORNING + timedelta(days=1)
        rewrite(store, "NEWS", key, having(**{field: int(tomorrow.timestamp())}))
        with pytest.raises(Hold, match="WINDOW_CLOSED"):
            act(env, "approve_question", key, store.get("NEWS", key)["revision"])
        assert "question_approval" not in store.get("NEWS", key)

        # Control: live row end past tomorrow morning allows approve, publish and approve_question.
        again(store, ready_saved)
        clock.at = ready_at
        live_end = int((MORNING + timedelta(days=3)).timestamp())
        rewrite(store, "NEWS", key, having(**{field: live_end}))
        act(env, "approve", key, store.get("NEWS", key)["revision"])
        clock.at = MORNING
        assert wake(env) == "PUBLISHED"
        clock.at = MORNING + timedelta(minutes=5)
        act(env, "approve_question", key, store.get("NEWS", key)["revision"])
        assert "question_approval" in store.get("NEWS", key)
