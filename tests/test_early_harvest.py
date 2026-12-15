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

OPEN = early.START.replace(hour=18, minute=15)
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
        early.LAST.replace(hour=18, minute=15),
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
