"""Owner-only early rehearsal. No observed metadata or network requests."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from moto import mock_aws
from test_daily_harvest import issue, item

from pjt03.adapters.dynamo import Store, create_fixture_table
from pjt03.adapters.dynamo import test_client as fixture_client
from pjt03.adapters.feed_http import HttpsFeed, Reply
from pjt03.common.clock import millis
from pjt03.daily import early
from pjt03.daily.harvest import HarvestError, fetch
from pjt03.daily.inbox import PK, collect, pk_for
from pjt03.daily.window import collection_window

OPEN = early.START.replace(hour=16, minute=0)
NEXT = early.START + timedelta(days=1)
GRANT = "b" * 64
ID = "2612.90001"


def ir(paper=ID, *, at=early.START, categories=("cs.IR",), **kwargs):
    return item(at, paper=paper, categories=categories, **kwargs)


@pytest.fixture
def replies(monkeypatch):
    queue = []

    def receive(self, source, headers):
        assert source.feed_url == "https://rss.arxiv.org/rss/cs.IR"
        assert source.source_id == "arxiv_cs_ir" and source.policy_id == early.POLICY_ID
        assert not headers and queue
        return queue.pop(0)

    monkeypatch.setattr(HttpsFeed, "get", receive)
    return queue


def fetch_early(now=OPEN):
    return fetch(now, start=early.START, end=NEXT, purpose="early")


@pytest.mark.parametrize(
    "other",
    [
        ir(categories=("cs.IR", "cs.CL")),
        ir(categories=("cs.CL", "cs.IR")),
        ir(categories=("cs.IR", "cs.cl")),
        ir(categories=("cs.CL",)),
        ir(categories=("cs.AI", "cs.IR")),
        ir(announce_type="cross"),
        ir(announce_type="replace", version=2),
        ir(announce_type="replace-cross", version=2),
        ir(version=2),
        ir(at=early.START - timedelta(seconds=1)),
    ],
)
def test_exclude_whole_paper_without_a_hold_in_any_order(replies, other):
    for items in [(other, ir()), (ir(), other, ir()), (other,)]:
        replies.append(issue(*items, at=OPEN))
        records = fetch_early()
        assert not records and not records.held
    replies.append(issue(other, ir(), ir("2612.90002", categories=("cs.IR", "cs.AI")), at=OPEN))
    (event,) = fetch_early()
    assert event.lead.version == "2612.90002v1"


def test_malformed_same_id_cannot_be_reintroduced(replies):
    replies.append(issue(ir(), ir(abstract=""), ir(), ir("2612.90002"), at=OPEN))
    records = fetch_early()
    assert records.held == 1 and [x.lead.version for x in records] == ["2612.90002v1"]
    replies.append(issue(ir(), ir(guid="oai:arXiv.org:2612.90002v1"), at=OPEN))
    with pytest.raises(HarvestError, match="INVALID_FEED"):
        fetch_early()


def test_schedule_and_fetch_deadlines(replies):
    assert collection_window(OPEN, "early", False).start == early.START
    last = early.LAST - timedelta(seconds=10)
    assert collection_window(last, "early", False).end == early.LAST
    assert collection_window(early.LAST.replace(hour=6, minute=44), "early", False).resume_only
    for when in (
        OPEN - timedelta(seconds=1),
        OPEN - timedelta(days=1),
        early.LAST.replace(hour=6, minute=45),
        early.LAST.replace(hour=16, minute=0),
        early.STOP,
    ):
        with pytest.raises(HarvestError, match="WINDOW_CLOSED"):
            collection_window(when, "early", False)
    for when in (OPEN - timedelta(seconds=1), NEXT, early.STOP):
        with pytest.raises(HarvestError, match="WINDOW_CLOSED|PURPOSE_DENIED"):
            fetch_early(when)
    with pytest.raises(HarvestError, match="PURPOSE_DENIED"):
        collection_window(OPEN, "early", True)


@mock_aws
def test_ir_partition_retry_and_resume(replies):
    db = fixture_client()
    settings = SimpleNamespace(
        purpose="early", env="local", fetch_enabled=False, table="pjt03-local-early"
    )
    store = Store(db, settings)
    create_fixture_table(db, store.table)
    pk = pk_for("early")
    assert pk == "INBOX#cs.IR"

    def run(at):
        return collect(store, at, purpose="early", grant=GRANT)

    replies.extend(
        [
            Reply(429, headers={"Retry-After": "950"}),
            issue(ir(), ir("2612.90002", announce_type="cross"), at=OPEN),
        ]
    )
    with pytest.raises(HarvestError, match="TEMPORARY_FAILURE"):
        run(OPEN)
    with pytest.raises(HarvestError, match="WAITING"):
        run(OPEN + timedelta(minutes=15))
    events = run(OPEN + timedelta(minutes=30))
    cutoff = NEXT.replace(hour=6, minute=45)
    assert events == run(cutoff - timedelta(seconds=1))
    assert len(events) == 1 and events[0].lead.source.source_id == early.SOURCE_ID
    with pytest.raises(HarvestError, match="WINDOW_CLOSED"):
        run(cutoff)
    assert not replies and not list(store.query(PK, ""))
    assert store.get(pk, "RUN#2026-12-16")["paper_ids"] == [ID]
    (saved,) = store.query(pk, "ITEM#")
    assert saved["expires_at"] == millis(cutoff) // 1000
    assert "2612.90002" not in str(saved)


def test_opening_minute_does_not_shift_midnight_or_the_daily_feed():
    assert collection_window(OPEN, "early", False).deadline_ms == millis(NEXT)
    overnight = collection_window(NEXT, "early", False)
    assert overnight.resume_only and overnight.day == OPEN.date().isoformat()
    with pytest.raises(HarvestError, match="WINDOW_CLOSED"):
        collection_window(NEXT.replace(hour=15, minute=59, second=59), "early", False)
    daily = OPEN.replace(year=2027, month=2, day=7)
    with pytest.raises(HarvestError, match="WINDOW_CLOSED"):
        collection_window(daily, "daily", False)
    assert not collection_window(daily.replace(hour=18, minute=0), "daily", False).resume_only


@pytest.mark.parametrize("fresh", [True, False])
@mock_aws
def test_delayed_issue_never_finalizes_as_empty(replies, fresh):
    db = fixture_client()
    settings = SimpleNamespace(
        purpose="early", env="local", fetch_enabled=False, table="pjt03-local-early"
    )
    store = Store(db, settings)
    create_fixture_table(db, store.table)
    stale = issue(at=OPEN - timedelta(days=1))
    replies.extend([stale, stale, issue(ir(), at=OPEN) if fresh else stale])

    def run(minutes):
        return collect(store, OPEN + timedelta(minutes=minutes), purpose="early", grant=GRANT)

    for delay in (0, 15):
        with pytest.raises(HarvestError, match="STALE_ISSUE") as error:
            run(delay)
        assert error.value.retry_at
    if fresh:
        assert len(run(33)) == 1
    else:
        for delay in (33, 48):
            with pytest.raises(HarvestError, match="STALE_ISSUE") as error:
                run(delay)
            assert not error.value.retry_at
        assert store.get(pk_for("early"), "RUN#2026-12-16")["status"] == "FAILED"
    assert not replies


def test_empty_weekday_requires_confirmation(replies):
    replies.append(issue(at=OPEN.replace(hour=14, minute=0)))
    result = fetch_early()
    assert not result and result.confirm_empty
    assert not replies


@pytest.mark.parametrize("kind", ["weekend", "excluded", "mixed"])
@mock_aws
def test_early_receipt_counts_only_and_no_second_get(replies, kind):
    db = fixture_client()
    settings = SimpleNamespace(
        purpose="early", env="local", fetch_enabled=False, table="pjt03-local-early"
    )
    store = Store(db, settings)
    create_fixture_table(db, store.table)
    items = []
    slot = OPEN.replace(day=19) if kind == "weekend" else OPEN
    day = slot.date().isoformat()
    rejected = int(kind != "weekend")
    mixed = int(kind == "mixed")
    if rejected:
        items.extend(
            [
                ir("2612.90101", at=early.START - timedelta(seconds=1), announce_type="cross"),
                ir("2612.90102", announce_type="cross", categories=("cs.CL", "cs.IR")),
                ir("2612.90103", categories=("cs.AI", "cs.IR")),
                ir("2612.90104", categories=("cs.IR", "cs.CL")),
                ir("2612.90105", categories=("cs.IR", "a!")),
            ]
        )
    if mixed:
        items.extend([ir(), ir(), ir("2612.90104"), ir("2612.90106", abstract="")])
    replies.append(issue(*items, at=slot))
    pk = pk_for("early")
    for at in [slot, slot + timedelta(minutes=15)]:
        events = collect(store, at, purpose="early", grant=GRANT)
        receipt = store.get(pk, f"TRY#{day}#1")
        counts = receipt["feed_counts"]
        assert counts == dict(
            received=len(items),
            outside_window=rejected,
            not_new=rejected,
            other_primary=rejected,
            cs_cl=rejected,
            invalid_category=rejected,
            held=mixed,
            duplicate_or_vetoed=2 * mixed,
            accepted=mixed,
        )
        assert all(type(value) is int for value in counts.values())
        assert store.get(pk, f"RUN#{day}")["count"] == len(events) == mixed
        assert not store.get(pk, f"TRY#{day}#2") and not replies


def test_count_conflicting_versions_separately_from_vetoed_and_duplicates(replies):
    replies.append(
        issue(
            ir(),
            ir(title="Conflicting title"),
            ir(),
            ir("2612.90202"),
            ir("2612.90202", categories=("cs.IR", "cs.CL")),
            ir("2612.90203"),
            ir("2612.90203"),
            at=OPEN,
        )
    )
    result = fetch_early()
    assert [event.lead.version for event in result] == ["2612.90203v1"]
    assert result.held == 3
    assert result.feed_counts == dict(
        received=7,
        outside_window=0,
        not_new=0,
        other_primary=0,
        cs_cl=1,
        invalid_category=0,
        held=3,
        duplicate_or_vetoed=2,
        accepted=1,
    )


@pytest.mark.parametrize(
    "case", ["two_empty", "http_between", "missed_start", "last_attempt", "late"]
)
@mock_aws
def test_empty_confirmation_shares_fetch_budget_and_deadline(replies, case):
    db = fixture_client()
    store = Store(
        db,
        SimpleNamespace(
            purpose="early", env="local", fetch_enabled=False, table="pjt03-local-early"
        ),
    )
    create_fixture_table(db, store.table)
    pk = pk_for("early")
    empty = issue(at=OPEN)
    failure = Reply(503)
    if case == "late":
        replies.append(empty)
        offsets = [468]  # 23:48 JST, next wake-up is after midnight.
    elif case == "missed_start":
        replies.extend([empty, empty])
        offsets = [60, 123]
    elif case == "http_between":
        replies.extend([empty, failure, empty])
        offsets = [0, 60, 123]
    else:
        replies.extend([failure, failure if case == "last_attempt" else empty, empty])
        offsets = [0, 15, 123 if case == "two_empty" else 30]
    for index, delay in enumerate(offsets):
        now = OPEN + timedelta(minutes=delay)
        if delay == 123:
            assert not collect(store, now, purpose="early", grant=GRANT)
            continue
        reason = "TEMPORARY_FAILURE" if replies[0] is failure else "EMPTY_UNCONFIRMED"
        with pytest.raises(HarvestError, match=reason) as exc:
            collect(store, now, purpose="early", grant=GRANT)
        if delay < offsets[-1]:
            assert exc.value.retry_at == millis(OPEN + timedelta(minutes=offsets[index + 1]))
            with pytest.raises(HarvestError, match="WAITING"):
                collect(store, now + timedelta(seconds=1), purpose="early", grant=GRANT)
        else:
            assert exc.value.retry_at == 0
    run = store.get(pk, "RUN#2026-12-16")
    assert run["status"] == ("DONE" if offsets[-1] == 123 else "FAILED")
    assert run["attempt_no"] == len(offsets) and not replies
    assert not list(store.query(pk, "ITEM#"))
