"""No external calls: in-process DynamoDB plus synthetic cs.CL responses."""

from datetime import timedelta

import pytest
from moto import mock_aws
from test_daily_harvest import issue, item

from pjt03.adapters.dynamo import Conflict, Store, create_fixture_table
from pjt03.adapters.dynamo import test_client as fixture_client
from pjt03.adapters.feed_http import HttpsFeed, Reply
from pjt03.common.clock import CANDIDATE_END, CANDIDATE_START, millis
from pjt03.common.config import DailyLedger, digest
from pjt03.daily.harvest import DAILY_START, EXTENDED_END, HarvestError
from pjt03.daily.inbox import PK, candidate_metadata, carry_forward, collect
from pjt03.daily.retention import expire
from pjt03.daily.window import collection_window

GRANT = digest(b"fictional-grant")
HOUR = timedelta(hours=1)
DAY = 24 * HOUR
AT = DAILY_START + 18 * HOUR
CAND = CANDIDATE_START + 18 * HOUR


@pytest.fixture
def stores(monkeypatch):
    # The real ledger requires the loopback endpoint. Moto must never send a request.
    monkeypatch.setattr(DailyLedger, "fetch_enabled", False)
    with mock_aws():
        client = fixture_client()
        daily, candidate = (Store(client, DailyLedger(p)) for p in ("daily", "candidate"))
        for store in (daily, candidate):
            create_fixture_table(client, store.table)
        yield daily, candidate


@pytest.fixture
def responses(monkeypatch):
    queue = []

    def get(self, source, headers):
        assert queue, "unexpected network call"
        return queue.pop(0)

    monkeypatch.setattr(HttpsFeed, "get", get)
    return queue


def daily(store, at=AT, grant=GRANT):
    return collect(store, at, purpose="daily", grant=grant)


def candidate(store, at=CAND, extended=False):
    return collect(store, at, purpose="candidate", grant=GRANT, extended=extended)


def test_daily_snapshot_grant_integrity_ttl_and_overnight(stores, responses):
    store, _ = stores
    responses.append(issue(*(item(AT, paper=f"2702.{n:05d}") for n in range(34)), at=AT))
    events = daily(store)
    assert len(events) == 34
    (attempt,) = store.query(PK, "TRY#")
    assert "feed_counts" not in attempt
    assert events == daily(store, AT + 12 * HOUR)
    assert events == daily(store, AT + HOUR)
    expiry = AT + 13 * HOUR + timedelta(minutes=15)
    pages = list(store.query(PK, "ITEM#"))
    assert len(pages) == 2
    assert all(p["expires_at"] == millis(expiry) // 1000 for p in pages)
    with pytest.raises(HarvestError, match="WINDOW_CLOSED"):
        daily(store, expiry)
    with pytest.raises(HarvestError, match="PURPOSE_DENIED"):
        daily(store, grant="b" * 64)
    pages[0]["items"][0]["title"] = "changed"
    store.commit(pages[0])
    with pytest.raises(HarvestError, match="RECOVERY_UNAVAILABLE"):
        daily(store)


def test_candidate_is_metadata_only(stores, responses):
    daily_store, store = stores
    secret = "Fictional description withheld from the inbox."
    responses.append(issue(item(CAND, abstract=secret), at=CAND))
    assert candidate(store) == candidate(store) == []
    (attempt,) = store.query(PK, "TRY#")
    assert "feed_counts" not in attempt
    for prefix in ("STATE", "RUN#", "TRY#", "ITEM#"):
        assert secret not in repr(list(store.query(PK, prefix)))
    (meta,) = candidate_metadata(store, GRANT)
    assert "facts" not in meta and meta["description_hash"] == digest(secret.encode())
    assert meta["published_at"] == millis(CAND)
    assert not candidate_metadata(store, "b" * 64)
    with pytest.raises(HarvestError, match="PURPOSE_DENIED"):
        candidate_metadata(daily_store, GRANT)
    with pytest.raises(HarvestError, match="PURPOSE_DENIED"):
        daily(store)


def test_window_and_explicit_extension(stores, responses):
    store, other = stores
    with pytest.raises(HarvestError, match="WINDOW_CLOSED"):
        daily(store, AT - HOUR)
    with pytest.raises(HarvestError, match="WINDOW_CLOSED"):
        candidate(other, CAND - DAY)
    with pytest.raises(HarvestError, match="WINDOW_CLOSED"):
        candidate(other, CANDIDATE_END + 18 * HOUR)
    with pytest.raises(HarvestError, match="WINDOW_CLOSED"):
        candidate(other, EXTENDED_END + 18 * HOUR, True)
    at = CANDIDATE_END + 18 * HOUR
    responses.append(issue(item(at), at=at))
    assert candidate(other, at, True) == []
    assert len(candidate_metadata(other, GRANT)) == 1


def test_single_wake_retry_at_and_exhaustion(stores, responses):
    store, _ = stores
    responses.extend([Reply(429, headers={"Retry-After": "1000"}), Reply(503), Reply(500)])
    with pytest.raises(HarvestError, match="TEMPORARY_FAILURE") as exc:
        daily(store)
    assert exc.value.retry_at == millis(AT + HOUR / 2)
    with pytest.raises(HarvestError, match="WAITING"):
        daily(store, AT + HOUR / 4)
    for n in (2, 3, 4):
        with pytest.raises(HarvestError, match="TEMPORARY_FAILURE"):
            daily(store, AT + n * HOUR / 4)
    assert len(list(store.query(PK, "TRY#"))) == 3


def test_interval_and_persistent_refusal(stores, responses):
    store, _ = stores
    carry_forward(store, dict(next_allowed_at=millis(AT) + 3000, extraneous="skip this field"))
    assert "extraneous" not in store.get(PK, "STATE")
    with pytest.raises(HarvestError, match="WAITING"):
        daily(store)
    responses.append(Reply(403))
    for at in (AT + HOUR, AT + DAY):
        with pytest.raises(HarvestError, match="FETCH_REFUSED") as exc:
            daily(store, at)
        assert exc.value.block


@pytest.mark.parametrize("elapsed", [timedelta(minutes=13, seconds=1), 6 * HOUR])
def test_orphaned_request_requires_review(stores, responses, monkeypatch, elapsed):
    store, _ = stores

    def crash(*args, **kwargs):
        raise RuntimeError

    monkeypatch.setattr(HttpsFeed, "get", crash)
    with pytest.raises(RuntimeError):
        daily(store)
    with pytest.raises(HarvestError, match="LEASE_BUSY"):
        daily(store, AT + timedelta(minutes=12))
    with pytest.raises(HarvestError, match="OUTCOME_UNKNOWN"):
        daily(store, AT + elapsed)
    (attempt,) = store.query(PK, "TRY#")
    assert attempt["status"] == "UNKNOWN" and store.get(PK, "STATE")["blocked"]


def test_cas_before_request(stores, responses, monkeypatch):
    store, _ = stores

    def race(*args, **kwargs):
        raise Conflict

    monkeypatch.setattr(store, "commit", race)
    with pytest.raises(HarvestError, match="STORE_CONFLICT"):
        daily(store)


def test_wait_boundary_and_unknown_result_block(stores, responses):
    from pjt03.run_control.policy import Failure

    store, other = stores
    responses.extend(
        [Reply(429, headers={"Retry-After": "86401"}), Failure("OUTCOME_UNKNOWN", unknown=True)]
    )
    with pytest.raises(HarvestError) as exc:
        daily(store)
    assert exc.value.block
    with pytest.raises(HarvestError, match="OUTCOME_UNKNOWN") as exc:
        candidate(other)
    assert exc.value.block
    assert candidate_metadata(other, GRANT) == []


def test_closed_when_response_arrives_too_late(stores, responses, monkeypatch):
    store, _ = stores
    at = AT + 6 * HOUR - timedelta(seconds=6)
    # Simulate an interrupted request spanning the end of the date.
    clock = iter([0, 0, 0, 8, 8])
    monkeypatch.setattr("pjt03.daily.inbox.monotonic", lambda: next(clock))
    responses.append(issue(item(at), at=at))
    with pytest.raises(HarvestError, match="WINDOW_CLOSED"):
        daily(store, at)
    assert not list(store.query(PK, "ITEM#"))


def test_closing_issue_before_midnight_only(stores, responses):
    _, store = stores
    responses.append(
        issue(item(CANDIDATE_END - HOUR), item(CANDIDATE_END, paper="2701.00001"), at=CANDIDATE_END)
    )
    assert candidate(store, CANDIDATE_END) == []
    assert candidate(store, CANDIDATE_END + timedelta(minutes=15)) == []
    (row,) = candidate_metadata(store, GRANT)
    assert row["published_at"] == millis(CANDIDATE_END - HOUR)


@pytest.mark.parametrize("end,extended", [(CANDIDATE_END, False), (EXTENDED_END, True)])
def test_closing_request_deadline_does_not_extend_publication_window(end, extended):
    slot = collection_window(end + HOUR - timedelta(milliseconds=1), "candidate", extended)
    assert slot.day == "CLOSE#" + end.date().isoformat()
    assert slot.deadline_ms == millis(end + HOUR)
    assert (slot.start, slot.end) == (CANDIDATE_START, end)
    assert not slot.resume_only and slot.expires_ms is None
    with pytest.raises(HarvestError, match="WINDOW_CLOSED"):
        collection_window(end + HOUR, "candidate", extended)


def test_rehearsal_and_daily_are_disjoint_even_at_the_overnight_cutoff():
    before = DAILY_START - 6 * HOUR
    resume = collection_window(DAILY_START, "rehearsal", False)
    assert resume.day == before.date().isoformat() and resume.resume_only
    assert resume.expires_ms == millis(DAILY_START + HOUR * 7.25)
    with pytest.raises(HarvestError, match="WINDOW_CLOSED"):
        collection_window(DAILY_START + HOUR * 7.25, "rehearsal", False)
    with pytest.raises(HarvestError, match="WINDOW_CLOSED"):
        collection_window(DAILY_START, "daily", False)
    with pytest.raises(HarvestError, match="WINDOW_CLOSED"):
        collection_window(AT, "rehearsal", False)
    assert collection_window(AT, "daily", False).start == DAILY_START


def test_grant_lost_between_pages_never_exposes_a_partial_candidate_run(stores, responses):
    _, store = stores
    store.commit(dict(pk="SETUP", sk="READY", purpose="candidate", grant=GRANT))
    responses.append(issue(*(item(CAND, paper=f"2612.{n:05d}") for n in range(33)), at=CAND))

    def check():
        if next(store.query(PK, "ITEM#"), None):
            raise ValueError("permission revoked")

    with pytest.raises(HarvestError, match="PERMISSION_CHANGED"):
        collect(store, CAND, purpose="candidate", grant=GRANT, revalidate=check)
    assert len(list(store.query(PK, "ITEM#"))) == 1
    assert store.get(PK, "STATE")["blocked"]
    assert not candidate_metadata(store, GRANT)
    assert next(store.query(PK, "RUN#"))["status"] == "FAILED"
    # The revoke command marks the ledger first and purges even unfinished snapshots.
    binding = store.get("SETUP", "READY")
    binding["revoked"] = True
    store.commit(binding)
    assert expire(store, CAND, revoke=True) == 1
    assert not list(store.query(PK, "ITEM#"))
    assert expire(store, CAND, revoke=True) == 0
