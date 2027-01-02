"""A saved issue that cannot be read in full. The operator can still open, hide and open again."""

from datetime import date, timedelta

import pytest
from test_admin_openapi import contract as contract
from test_approval_target import A, B, decide, desk, prepare, publish
from test_daily_cycle import MORNING
from test_early_operations import isolated as isolated
from test_manual_visibility import DUE_DAY
from test_operations import call, mock_services, start, wake
from test_operations import env as env

from pjt03.common.clock import moment
from pjt03.common.config import Hold
from pjt03.daily.desk import Desk
from pjt03.daily.publication import _snapshot_digest, issue_entries, publication_metrics
from pjt03.daily.supply_report import build_report
from pjt03.operations.insights import zero_reason

SNAPSHOT = "publication_snapshot"
ALL, UNCLEAR = object(), None
BLANK = ("", " ", "\u3000")


def without(*names):
    return lambda issue: {k: v for k, v in issue.items() if k not in names}


def having(**values):
    return lambda issue: issue | values


def twice(issue):
    return issue | {k: issue[k][:1] * 2 for k in ("ids", "seals")}


def first(name, value):
    return lambda issue: issue | {name: [value, *issue[name][1:]]}


def old(damage):
    """The same damage to an issue of the first form, which kept no snapshot."""
    return lambda issue: without(SNAPSHOT)(damage(issue))


def signed(grant):
    """The digest agrees with the grant that is written there."""

    def damage(issue):
        saved = {k: v for k, v in issue[SNAPSHOT].items() if k != "digest"}
        saved["digest"] = _snapshot_digest(grant, issue["sk"], issue["cutoff"], saved)
        return issue | {"grant": grant, SNAPSHOT: saved}

    return damage


def other_seal(issue):
    return issue | dict(seals=["0" * 64, *issue["seals"][1:]])


def none(form):
    """A morning that says it had no article, as it was saved at first or is signed today."""

    def damage(issue):
        issue = having(ids=[], seals=[], pending=0, partial=False)(issue)
        if form == "missing":
            return issue
        if form != "signed":
            return without(SNAPSHOT, *["seals"] * (form == "no_seals"))(issue)
        snapshot = issue[SNAPSHOT] | dict(
            approved_at_cutoff=0, publishable_at_release=0, approved=[], expected=[]
        )
        return signed(issue["grant"])(issue | {SNAPSHOT: snapshot})

    return damage


# What is wrong, the number of the morning, its integrity, and whether a question may be added.
CASES = [
    (having(), ALL, "OK", True),
    (without(SNAPSHOT), ALL, None, True),
    (without(SNAPSHOT, "seals"), ALL, None, False),
    (without("pending"), ALL, "OK", True),
    (having(ids=[], seals=[]), UNCLEAR, "MISSING", False),
    (other_seal, ALL, "UNAPPROVED", False),
    (twice, UNCLEAR, "MISMATCH", False),
    (having(ids=[]), UNCLEAR, "UNKNOWN", False),
    (having(ids=7), UNCLEAR, "UNKNOWN", False),
    (having(seals=7), UNCLEAR, "UNKNOWN", False),
    (without("ids"), UNCLEAR, "UNKNOWN", False),
    (without("ids", "pending"), UNCLEAR, "UNKNOWN", False),
    (without("ids", SNAPSHOT), UNCLEAR, "UNKNOWN", False),
    (without("grant"), ALL, "UNKNOWN", False),
    (without("grant", SNAPSHOT), ALL, "UNKNOWN", False),
    (having(grant=7), ALL, "UNKNOWN", False),
    *[(having(grant=v), ALL, "UNKNOWN", False) for v in BLANK],
    *[(old(having(grant=v)), ALL, "UNKNOWN", False) for v in BLANK],
    *[(signed(v), ALL, "UNKNOWN", False) for v in BLANK],
    *[(first(name, v), UNCLEAR, "UNAPPROVED", False) for v in BLANK for name in ("ids", "seals")],
    *[(old(first(name, v)), UNCLEAR, "UNKNOWN", False) for v in BLANK for name in ("ids", "seals")],
    (having(cutoff="x"), ALL, "UNKNOWN", False),
    (having(**{SNAPSHOT: "x"}), ALL, "UNKNOWN", False),
    # Another grant is a real one. Its issue is not of this board, as before.
    (having(grant="0" * 64), UNCLEAR, None, False),
    (old(having(grant="0" * 64)), UNCLEAR, None, False),
    (having(grant="0" * 64, partial=True), UNCLEAR, None, False),
    (having(partial=True), ALL, "OK", True),
    (without("partial"), ALL, "OK", True),
    (without("at"), ALL, "OK", False),
    (having(at="x"), ALL, "OK", False),
    (having(at=10**18), ALL, "OK", False),
]


@pytest.fixture(params=["manual", "pinned", "daily"])
def issued(request, monkeypatch):
    """Published without the questions, which may still be added."""
    if request.param != "daily":
        ledger = request.getfixturevalue("isolated")
        prepare(ledger, monkeypatch, pinned=request.param == "pinned")
        for key in (A, B):
            decide(ledger, key=key)
        assert publish(ledger)["ids"] == [A, B]
        return ledger, desk(ledger).store, str(DUE_DAY), [A, B]
    ledger = request.getfixturevalue("env")
    mock_services(ledger, monkeypatch)
    start(ledger)
    assert wake(ledger) == "DONE"
    (draft,) = call(ledger, "admin/desk")["articles"]
    act(ledger, "approve", draft["id"], draft["version"])
    ledger[1].at = MORNING
    assert wake(ledger) == "PUBLISHED"
    return ledger, ledger[0], str(MORNING.date()), [draft["id"]]


def items(store):
    pages = store.client.get_paginator("scan").paginate(TableName=store.table)
    return [row for page in pages for row in page["Items"]]


def act(ledger, action, key, version):
    body = dict(id=key, version=version, action=action, reason="架空の判断", confirmed=True)
    if action == "approve":
        body["confirmed_article_format"] = "legacy"
    call(ledger, "admin/decision", body)


def again(store, saved):
    """The same morning again."""
    for row in items(store):
        key = {k: row[k] for k in ("pk", "sk")}
        store.client.delete_item(TableName=store.table, Key=key)
    for row in saved:
        store.client.put_item(TableName=store.table, Item=row)


def rewrite(store, pk, sk, damage):
    row = store.get(pk, sk)
    store.commit(damage(row) | dict(revision=row["revision"]))


def remove(store, pk, sk):
    store.client.delete_item(TableName=store.table, Key=store.key(pk, sk))


@pytest.fixture
def told(monkeypatch):
    """What the list of the operator says about today, each time it is read."""
    whole, seen = Desk.listing, []

    def listing(self, *args, **kwargs):
        rows, status = whole(self, *args, **kwargs)
        seen.append(status)
        return rows, status

    monkeypatch.setattr(Desk, "listing", listing)
    return seen


def test_a_damaged_issue_never_keeps_the_operator_out(issued, contract):
    ledger, store, day, keys = issued
    saved = items(store)

    def begin(damage):
        again(store, saved)
        rewrite(store, "ISSUE", day, damage)

    def board():
        view = call(ledger, "admin/desk")
        contract.validate(view)
        (row,) = [d for d in view["insights"]["days"] if d["day"] == day]
        offered = {i["id"] for i in view["articles"] if i.get("can_schedule_question")}
        assert "zero_reason" not in row
        return (row["published"], row["publication_integrity"], row["visible"]), offered

    def shown():
        """An article that its issue does not name is not among them. See test_reader_issue."""
        user = "owner" if len(keys) == 2 else "fictional-reader-one"
        return len(call(ledger, "v1/news", user=user)["items"])

    for n, (damage, number, integrity, addable) in enumerate(CASES):
        number = len(keys) if number is ALL else number
        hidden = None if number is integrity is None else 0
        begin(damage)
        opened = shown() or hidden
        assert board() == ((number, integrity, opened), set(keys) if addable else set()), n
        version = store.get("NEWS", keys[0])["revision"]
        if addable:
            act(ledger, "approve_question", keys[0], version)
            begin(damage)
        else:
            with pytest.raises(Hold, match="WINDOW_CLOSED"):
                act(ledger, "approve_question", keys[0], version)
        for key in keys:
            act(ledger, "hide", key, store.get("NEWS", key)["revision"])
        assert board() == ((number, integrity, hidden), set()), n


def test_a_day_is_told_in_full_only_from_an_issue_that_can_be_read(issued, told):
    """Also once its articles are hidden. An issue of another grant tells nothing at all."""
    ledger, store, day, keys = issued
    saved = items(store)
    clock = f"　{moment(store.get('ISSUE', day)['at']):%H時%M分} 更新"
    new = f"本日の新着 {len(keys)} 件"
    unsure = (new + "（一部未確認）", "本日の更新は未完了です")
    fewer = f"本日の新着 {len(keys) - 1} 件（一部未確認）" if keys[1:] else unsure[1]
    nothing = unsure[1:] * 2
    for damage, before, after, timed in [
        (having(), new, "本日の掲載は見送り", True),
        (without(SNAPSHOT, "seals"), new, "本日の掲載は見送り", True),
        (without("pending"), new, "本日の掲載は見送り", True),
        (without("partial"), *unsure, True),
        (other_seal, fewer, unsure[1], True),
        (having(at="x"), *unsure, False),
        (having(partial=True), *unsure, True),
        (having(ids=[], seals=[]), *nothing, True),
        (twice, *nothing, True),
        (first("ids", ""), fewer, unsure[1], True),
        (first("seals", " "), fewer, unsure[1], True),
        (old(twice), *nothing, True),
        (having(ids=7), *nothing, True),
        (having(cutoff="x"), *unsure, True),
        (without("grant"), *nothing, False),
        (having(grant=" "), *nothing, False),
        (signed(""), *nothing, False),
        (having(grant="0" * 64), *["本日の更新待ち"] * 2, False),
        (having(grant="0" * 64, partial=True), *["本日の更新待ち"] * 2, False),
        (old(having(grant="0" * 64, partial=True)), *["本日の更新待ち"] * 2, False),
    ]:
        again(store, saved)
        rewrite(store, "ISSUE", day, damage)
        if getattr(store, "target", None) is not None:
            # Stage 4: first verify SIM#ISSUE damage alone does not break READ#ISSUE status,
            # then apply the same damage to READ#ISSUE and verify strict fail-closed status.
            call(ledger, "admin/desk")
            assert told[-1] == new + clock

            from pjt03.adapters.dynamo import pack
            from pjt03.daily.read_model import read_pk

            issue_pk = read_pk(store.target["ledger"], "ISSUE")
            read_issue = store.get(issue_pk, day)
            damaged_read = damage(read_issue)
            store.client.put_item(
                TableName=store.table, Item=pack(damaged_read | dict(pk=issue_pk))
            )
            intact_case = damaged_read == read_issue
            partial_only = (
                not intact_case
                and damaged_read.get("partial") is True
                and damaged_read == (read_issue | dict(partial=True))
            )
            exp_before = (
                new + clock
                if intact_case
                else new + "（一部未確認）" + clock
                if partial_only
                else "本日の更新は未完了です"
            )
            exp_after = (
                "本日の掲載は見送り" + clock
                if intact_case
                else "本日の更新は未完了です" + clock
                if partial_only
                else "本日の更新は未完了です"
            )
            call(ledger, "admin/desk")
            assert told[-1] == exp_before
            for key in keys:
                act(ledger, "hide", key, store.get("NEWS", key)["revision"])
            call(ledger, "admin/desk")
            assert told[-1] == exp_after
            continue
        call(ledger, "admin/desk")
        assert told[-1] == before + clock * timed
        for key in keys:
            act(ledger, "hide", key, store.get("NEWS", key)["revision"])
        call(ledger, "admin/desk")
        assert told[-1] == after + clock * timed


def supplied(store, day):
    """The same day in the report on the supply, made from the rows as they are saved."""
    found = {pk: {row["sk"]: row for row in store.query(pk, "")} for pk in ("NIGHT", "ISSUE")}
    end = str(date.fromisoformat(day) + timedelta(days=1))
    report = build_report(
        dict(start_day=day, end_day=end, nights=found["NIGHT"], issues=found["ISSUE"])
        | dict(news=list(store.query("NEWS", "")), news_complete=True)
    )
    return report["days"][0]["published"], report["days"][0]["low_publication"]


@pytest.mark.parametrize("form", ["no_seals", "old", "signed", "missing"])
def test_a_morning_without_articles_is_told_only_if_no_article_was_published(
    issued, told, contract, form
):
    """An article of the same day and grant says otherwise, also once it is hidden or archived.

    Articles that are known to be missing stay so. Only their number is not told any more.
    """
    ledger, store, day, keys = issued
    saved, before = items(store), str(date.fromisoformat(day) - timedelta(days=1))
    missing, old = form == "missing", form in ("no_seals", "old")
    approved = len(keys) if missing else None if old else 0

    pinned = getattr(store, "target", None) is not None

    def rewrite_issue_both(fn):
        rewrite(store, "ISSUE", day, fn)
        if pinned:
            from pjt03.adapters.dynamo import pack
            from pjt03.daily.read_model import read_pk

            issue_pk = read_pk(store.target["ledger"], "ISSUE")
            ri = store.get(issue_pk, day)
            damaged = fn(ri)
            if form == "signed":
                damaged = damaged | dict(first_revisions=[])
            store.client.put_item(TableName=store.table, Item=pack(damaged | dict(pk=issue_pk)))

    def mutate_news_both(key, fn):
        if pinned:
            from pjt03.adapters.dynamo import pack
            from pjt03.daily.read_model import read_news_sk, read_pk

            news_pk = read_pk(store.target["ledger"], "NEWS")
            pub_rev = store.get("NEWS", key)["published_revision"]
            body_sk = read_news_sk(key, pub_rev, question=False)
            if fn is None:
                store.client.delete_item(
                    TableName=store.table, Key=pack({"pk": news_pk, "sk": body_sk})
                )
            else:
                body = store.get(news_pk, body_sk)
                if body:
                    damaged = fn(body)
                    if "archived_at" in damaged:
                        # READ#NEWS has no archived_at field; keep body present on today to
                        # confirm an archived article's READ#NEWS still blocks EMPTY.
                        damaged = {k: v for k, v in damaged.items() if k != "archived_at"}
                    store.client.put_item(
                        TableName=store.table, Item=pack(damaged | dict(pk=news_pk))
                    )
        rewrite(store, "NEWS", key, fn) if fn else remove(store, "NEWS", key)

    def check(number, integrity, approved, visible, status):
        view = call(ledger, "admin/desk")
        contract.validate(view)
        (row,) = [d for d in view["insights"]["days"] if d["day"] == day]
        assert (row["published"], row["publication_integrity"]) == (number, integrity)
        assert row["approved_at_cutoff"] == row["publishable_at_release"] == approved
        expected_status = "本日の更新は未完了です" if pinned and form != "signed" else status
        assert row["visible"] == visible and told[-1].split("\u3000")[0] == expected_status
        assert ("zero_reason" in row) == (number == 0 and not missing)
        assert supplied(store, day) == (number, None if number is None else True)

    def unsure():
        integrity = "MISSING" if missing else "UNKNOWN"
        check(None, integrity, approved or None, 0, "本日の更新は未完了です")

    rewrite_issue_both(none(form))
    unsure()
    for key in keys:
        act(ledger, "hide", key, store.get("NEWS", key)["revision"])
        unsure()

    # An archived article leaves every list, and still was published. It is hidden here or not.
    for hidden in (True, False):
        if not hidden:
            again(store, saved)
            rewrite_issue_both(none(form))
        for key in keys:
            mutate_news_both(key, having(archived_at=1))
        unsure()

    # One article of that day is enough, whatever follows it.
    again(store, saved)
    rewrite_issue_both(none(form))
    for key in sorted(keys)[1:]:
        mutate_news_both(key, having(listed=before))
    unsure()

    # None of these was published by this issue. The morning really had no article.
    for other in (
        None,
        having(listed=before),
        having(listed=before, archived_at=1),
        having(grant="0" * 64),
        lambda row: without("listed", "rank")(row) | dict(state="HIDDEN"),
        lambda row: without("listed", "rank")(row) | dict(state="APPROVED", archived_at=1),
    ):
        again(store, saved)
        rewrite_issue_both(none(form))
        for key in keys:
            mutate_news_both(key, other)
        if missing:
            check(0, "MISSING", approved, 0, "本日の更新は未完了です")
        else:
            check(0, None if old else "OK", approved, 0, "本日の新着なし")


def test_an_issue_is_counted_only_on_known_grounds_and_can_always_be_hidden(issued):
    """By its own grant, or by the night of the same day once it names none."""
    ledger, store, day, keys = issued
    store.commit(
        dict(store.get("MONITOR", day), pk="MONITOR", sk=day)
        | dict(state="CHECK_REQUIRED", reason="PARTIAL")
    )
    saved, other = items(store), having(grant="0" * 64)
    assert store.get("NIGHT", day)

    def board():
        view = call(ledger, "admin/desk")["insights"]["days"]
        (row,) = [d for d in view if d["day"] == day]
        return {k: row[k] for k in ("published", "publication_integrity", "visible", "monitor")}

    unnamed = [without("grant"), having(grant=""), having(grant=7)]
    for night in ("own", "other", None):
        for damage in (intact := having(), *unnamed, other):
            again(store, saved)
            rewrite(store, "ISSUE", day, damage)
            if getattr(store, "target", None) is not None:
                from pjt03.adapters.dynamo import pack
                from pjt03.daily.read_model import read_pk

                issue_pk = read_pk(store.target["ledger"], "ISSUE")
                ri = store.get(issue_pk, day)
                store.client.put_item(
                    TableName=store.table, Item=pack(damage(ri) | dict(pk=issue_pk))
                )
            if night == "other":
                rewrite(store, "NIGHT", day, other)
            elif night is None:
                remove(store, "NIGHT", day)
            own, tonight = damage is intact, night == "own"
            counted = own or (tonight and damage in unnamed)
            expected = dict(
                published=len(keys) if counted else None,
                publication_integrity=("OK" if own else "UNKNOWN") if counted else None,
                # A reader finds them only in an issue that names its own grant.
                visible=len(keys) if own else 0 if counted else None,
                monitor="CHECK_REQUIRED" if own or tonight else None,
            )
            assert board() == expected
            for key in keys:
                act(ledger, "hide", key, store.get("NEWS", key)["revision"])
            assert board() == expected | dict(visible=0 if counted else None)


@pytest.mark.parametrize(
    "damage",
    [
        *[dict(listed=v) for v in ("2027-02-31", "20270208", 7)],
        *[dict(rank=v) for v in ("1", True, 0, -1)],
        None,
    ],
)
def test_an_article_without_a_real_place_stops_neither_list(issued, damage):
    """Only this article leaves the lists, and the operator can still hide it."""
    ledger, store, day, keys = issued
    row = store.get("NEWS", keys[0])
    wrong = row | damage if damage else {k: v for k, v in row.items() if k != "rank"}
    store.commit(wrong)
    if getattr(store, "target", None) is not None:
        from pjt03.adapters.dynamo import pack
        from pjt03.daily.read_model import read_news_sk, read_pk

        news_pk = read_pk(store.target["ledger"], "NEWS")
        body_sk = read_news_sk(keys[0], row["published_revision"], question=False)
        read_row = store.get(news_pk, body_sk)
        bad_read = (
            read_row | damage if damage else {k: v for k, v in read_row.items() if k != "rank"}
        )
        store.client.put_item(TableName=store.table, Item=pack(bad_read | dict(pk=news_pk)))

    def shown():
        (found,) = [d for d in call(ledger, "admin/desk")["insights"]["days"] if d["day"] == day]
        user = "owner" if len(keys) == 2 else "fictional-reader-one"
        items = call(ledger, "v1/news", user=user)["items"]
        return found["published"], found["visible"], [i["entry_id"] for i in items]

    assert shown() == (len(keys), len(keys) - 1, keys[1:])
    act(ledger, "hide", keys[0], store.get("NEWS", keys[0])["revision"])
    assert shown() == (len(keys), len(keys) - 1, keys[1:])


def test_which_articles_an_issue_names():
    assert issue_entries({}) is None
    assert issue_entries(dict(ids=["a", "b"])) == [("a", None), ("b", None)]
    assert issue_entries(dict(ids=["a"], seals=["s"])) == [("a", "s")]
    assert issue_entries(dict(ids=[], seals=[])) == []
    for ids, seals in [(["a"], []), (["a", "a"], ["s", "t"]), ([1], ["s"]), (["a"], [1])]:
        assert issue_entries(dict(ids=ids, seals=seals)) is None
    for blank in BLANK:
        assert issue_entries(dict(ids=[blank])) is None
        assert issue_entries(dict(ids=["a"], seals=[blank])) is None
    assert issue_entries({"ids": ["a"], SNAPSHOT: {}}) is None
    assert publication_metrics({})["publication_integrity"] is None


def test_a_damaged_cutoff_or_number_says_nothing_about_a_morning_without_articles():
    night = dict(state="DONE", received=1, skipped=0, related=1)
    rejected = dict(operator_log=[dict(action="reject", at=1)])
    told = zero_reason(night, dict(ids=[], cutoff=2), [rejected])
    assert "却下" in told
    for issue in (dict(ids=[], cutoff="x"), dict(ids=[], cutoff="x", pending="x")):
        assert zero_reason(night, issue, [rejected]) not in (None, told)
