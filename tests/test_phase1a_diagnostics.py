"""Offline tests for Issue #90 Phase 1A structured diagnostics and detail codes."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from moto import mock_aws
from test_daily_harvest import issue, item
from test_discovery_pipeline import DATA, DAY, MODELS, NOW, POLICIES, UNTIL

from pjt03.adapters.dynamo import Store, create_fixture_table
from pjt03.adapters.dynamo import test_client as fixture_client
from pjt03.adapters.feed_http import HttpsFeed, Reply
from pjt03.common.clock import JST, FixtureClock, millis, utc
from pjt03.common.config import ConfigError, DailyLedger, Hold, OperationsLedger, digest, encoded
from pjt03.common.diagnostics import (
    DETAIL_CODES,
    LOG_MAX_BYTES,
    LOGGER,
    emit_fetch_log,
    emit_job_exception_log,
    format_log_line,
    record_detail,
    safe_elapsed_ms,
    trial_diagnostics,
)
from pjt03.common.rehearsal import rehearsal
from pjt03.daily.harvest import DAILY_START, HarvestError
from pjt03.daily.inbox import PK as INBOX_PK
from pjt03.daily.inbox import _check_active, collect
from pjt03.daily.source_outcomes import display as display_source_outcomes
from pjt03.discovery import board
from pjt03.discovery.primary import Refused, safe_get
from pjt03.discovery.runs import CURVE, HUB, Runs
from pjt03.discovery.types import Invalid
from pjt03.operations import shared_io, worker

GRANT = digest(b"phase1a-grant")
AT = DAILY_START + timedelta(hours=18)
SECRET = "SECRET_CANARY_DO_NOT_LEAK_90"
SECRET_URL = f"https://example.invalid/feed?token={SECRET}"


class _CaptureHandler(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


class _ExplodingHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        raise RuntimeError(f"boom {SECRET}")


@pytest.fixture
def captured_logs():
    handler = _CaptureHandler()
    old_handlers = list(LOGGER.handlers)
    old_propagate = LOGGER.propagate
    old_level = LOGGER.level
    LOGGER.handlers = [handler]
    LOGGER.propagate = False
    LOGGER.setLevel(logging.INFO)
    try:
        yield handler.records
    finally:
        LOGGER.handlers = old_handlers
        LOGGER.propagate = old_propagate
        LOGGER.setLevel(old_level)


@pytest.fixture
def daily_store(monkeypatch):
    monkeypatch.setattr(DailyLedger, "fetch_enabled", False)
    with mock_aws():
        client = fixture_client()
        store = Store(client, DailyLedger("daily"))
        create_fixture_table(client, store.table)
        yield store


@pytest.fixture
def discovery_store():
    with mock_aws():
        client = fixture_client()
        client.create_table(
            TableName=OperationsLedger.table,
            KeySchema=[
                dict(AttributeName="pk", KeyType="HASH"),
                dict(AttributeName="sk", KeyType="RANGE"),
            ],
            AttributeDefinitions=[dict(AttributeName=k, AttributeType="S") for k in ("pk", "sk")],
            BillingMode="PAY_PER_REQUEST",
        )
        store = Store(client, OperationsLedger())
        store.commit(
            dict(
                pk="SETUP",
                sk="READY",
                purpose="daily",
                grant="g",
                until=UNTIL,
                limit=550000,
                discovery={p.route: p.fingerprint for p in POLICIES},
            )
        )
        yield store


class _RehearsalIO:
    def __init__(self, *, feed_reply=None, doc=None, record_missing=True):
        self.feed_reply = feed_reply
        self.doc = doc
        self.record_missing = record_missing

    def feed(self, source):
        if self.feed_reply is None:
            if self.record_missing:
                record_detail("REHEARSAL_NO_INPUT")
            return Reply(503)
        return self.feed_reply

    def document(self, url):
        if self.doc is None and self.record_missing:
            record_detail("REHEARSAL_NO_INPUT")
        return self.doc


class _FakeConn:
    def __init__(self, *, connect_exc=None, response=None):
        self.connect_exc = connect_exc
        self.response = response
        self.sock = Mock()

    def connect(self):
        if self.connect_exc is not None:
            raise self.connect_exc

    def request(self, *args, **kwargs):
        pass

    def getresponse(self):
        return self.response

    def close(self):
        pass


def _parse_lines(records: list[logging.LogRecord]) -> list[dict]:
    parsed = []
    for rec in records:
        msg = rec.getMessage()
        assert "\n" not in msg
        assert len((msg + "\n").encode("utf-8")) <= LOG_MAX_BYTES
        parsed.append(json.loads(msg))
    return parsed


@pytest.mark.parametrize(
    "case,expected_detail,expected_status",
    [
        ("rehearsal_missing", "REHEARSAL_NO_INPUT", "SETTLED"),
        ("transport", "TRANSPORT", "SETTLED"),
        ("http_503", "HTTP_STATUS", "SETTLED"),
        ("invalid_format", "INVALID_FORMAT", "SETTLED"),
        ("unclassified", "UNCLASSIFIED", "SETTLED"),
        ("success", None, "SETTLED"),
    ],
)
def test_arxiv_phase1a_matrix(
    daily_store, captured_logs, monkeypatch, case, expected_detail, expected_status
):
    if case == "rehearsal_missing":
        io_ctx = _RehearsalIO(feed_reply=None, record_missing=True)
        token = rehearsal.set(io_ctx)
        try:
            with pytest.raises(HarvestError, match="TEMPORARY_FAILURE"):
                collect(daily_store, AT, purpose="daily", grant=GRANT)
        finally:
            rehearsal.reset(token)
    elif case == "transport":
        monkeypatch.setattr(
            "pjt03.daily.harvest.HttpsFeed",
            lambda *a, **kw: HttpsFeed(
                a[0],
                connection_factory=lambda *ca, **ckw: _FakeConn(
                    connect_exc=TimeoutError(f"connect timeout {SECRET_URL}")
                ),
            ),
        )
        with pytest.raises(HarvestError, match="TEMPORARY_FAILURE"):
            collect(daily_store, AT, purpose="daily", grant=GRANT)
    elif case == "http_503":
        monkeypatch.setattr(HttpsFeed, "get", lambda self, s, h: Reply(503))
        with pytest.raises(HarvestError, match="TEMPORARY_FAILURE"):
            collect(daily_store, AT, purpose="daily", grant=GRANT)
    elif case == "invalid_format":
        monkeypatch.setattr(
            HttpsFeed, "get", lambda self, s, h: Reply(200, f"<broken>{SECRET}".encode())
        )
        with pytest.raises(HarvestError, match="INVALID_FEED"):
            collect(daily_store, AT, purpose="daily", grant=GRANT)
    elif case == "unclassified":
        # Unknown-origin failure (no detail recorded by synthetic Failure return).
        monkeypatch.setattr(
            HttpsFeed,
            "get",
            lambda self, s, h: (_ for _ in ()).throw(HarvestError("TEMPORARY_FAILURE")),
        )
        with pytest.raises(HarvestError, match="TEMPORARY_FAILURE"):
            collect(daily_store, AT, purpose="daily", grant=GRANT)
    else:
        monkeypatch.setattr(HttpsFeed, "get", lambda self, s, h: issue(item(AT), at=AT))
        assert len(collect(daily_store, AT, purpose="daily", grant=GRANT)) == 1
        # Cached re-read must emit zero extra logs and zero extra DB writes.
        assert (
            len(collect(daily_store, AT + timedelta(minutes=15), purpose="daily", grant=GRANT)) == 1
        )

    (attempt,) = daily_store.query(INBOX_PK, "TRY#")
    assert attempt["status"] == expected_status
    assert type(attempt["elapsed_ms"]) is int and attempt["elapsed_ms"] >= 0
    lines = _parse_lines(captured_logs)
    assert len(lines) == 1
    log = lines[0]
    assert log["source_id"] == "arxiv"
    assert log["stage"] == "fetch"
    if expected_detail is None:
        assert "detail" not in attempt
        assert "detail" not in log
        assert log["status"] == "DONE"
    else:
        assert attempt["detail"] == expected_detail
        assert log["detail"] == expected_detail
    assert SECRET not in json.dumps(log)
    assert SECRET not in repr(attempt)


@pytest.mark.parametrize(
    "route,slot,endpoint,ok_payload",
    [
        ("durability", "releases", CURVE, encoded(DATA)),
        ("hf_hub", "createdAt", HUB.format("createdAt"), encoded(MODELS)),
    ],
)
@pytest.mark.parametrize(
    "case,expected_detail",
    [
        ("rehearsal_missing", "REHEARSAL_NO_INPUT"),
        ("unknown_none", "UNCLASSIFIED"),
        ("transport", "TRANSPORT"),
        ("http_503", "HTTP_STATUS"),
        ("invalid_format", "INVALID_FORMAT"),
        ("invalid_json", "INVALID_FORMAT"),
        ("conflict", "UNCLASSIFIED"),
        ("success", None),
    ],
)
def test_discovery_phase1a_matrix(
    discovery_store, captured_logs, route, slot, endpoint, ok_payload, case, expected_detail
):
    policy = next(p for p in POLICIES if p.route == route)
    clock = FixtureClock(NOW)
    rehearsal_token = None
    if case == "rehearsal_missing":
        rehearsal_token = rehearsal.set(_RehearsalIO(doc=None, record_missing=True))
        getter = safe_get
    elif case == "unknown_none":
        rehearsal_token = rehearsal.set(_RehearsalIO(doc=None, record_missing=False))
        getter = safe_get
    elif case == "transport":

        def getter(url, allowed, **kw):
            raise TimeoutError(f"read timeout {SECRET_URL}")
    elif case == "http_503":

        def getter(url, allowed, **kw):
            raise Refused(503, None)
    elif case == "invalid_format":
        rehearsal_token = rehearsal.set(_RehearsalIO(doc=b"", record_missing=False))
        getter = safe_get
    elif case == "invalid_json":

        def getter(url, allowed, **kw):
            return f"{{bad {SECRET}".encode()
    elif case == "conflict":

        def getter(url, allowed, **kw):
            record_detail("TRANSPORT")
            record_detail("INVALID_FORMAT")
            raise Invalid(SECRET)
    else:

        def getter(url, allowed, **kw):
            return ok_payload

    runs = Runs(discovery_store, clock, DAY, "g", get=getter)
    try:
        res = runs.discover(policy, slot)
        # Re-reading existing RUN# slot must not emit a second log line.
        cached = runs.discover(policy, slot)
        assert cached.status == res.status
    finally:
        if rehearsal_token is not None:
            rehearsal.reset(rehearsal_token)

    row = discovery_store.get(runs.partition(route), "RUN#" + slot)
    assert type(row["elapsed_ms"]) is int and row["elapsed_ms"] >= 0
    lines = _parse_lines(captured_logs)
    assert len(lines) == 1
    log = lines[0]
    assert log["source_id"] == route
    assert log["stage"] == "fetch"
    if expected_detail is None:
        assert "detail" not in row
        assert "detail" not in log
        assert res.status == "DONE"
    else:
        assert row["detail"] == expected_detail
        assert log["detail"] == expected_detail
    # Public / admin outcome views must not leak new internal diagnostic fields.
    assert "detail" not in repr(res)
    assert "elapsed_ms" not in repr(res)
    assert SECRET not in json.dumps(log)
    assert SECRET not in repr(row)


def test_safe_get_invalid_preserves_detail_and_deadline_beats_truncation(monkeypatch):
    with trial_diagnostics() as diag:
        with pytest.raises(Invalid):
            safe_get("http://insecure.invalid/x", ("http://insecure.invalid/x",))
        assert diag.resolve_failure_detail() == "INVALID_FORMAT"

    import pjt03.discovery.primary as primary_mod

    # Bad Content-Type must be classified as INVALID_FORMAT (not swallowed as UNCLASSIFIED).
    class _BadHeaderResp:
        status = 200
        length = 10

        def __init__(self):
            self.headers = self

        def get_all(self, name, default=None):
            return [f"text/html; x={SECRET}"] if name == "Content-Type" else default

        def get_content_type(self):
            return "text/html"

        def get(self, name, default=None):
            return "identity" if name == "Content-Encoding" else default

        def read(self, n):
            return b"{}"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    with trial_diagnostics() as diag:
        monkeypatch.setattr(
            primary_mod, "HTTPSConnection", lambda *a, **kw: _FakeConn(response=_BadHeaderResp())
        )
        with pytest.raises(Invalid):
            safe_get(CURVE, (CURVE,))
        assert diag.resolve_failure_detail() == "INVALID_FORMAT"

    # Empty read after deadline must be classified as TRANSPORT, not INVALID_FORMAT.
    class _TimeoutResp:
        status = 200
        length = 0

        def __init__(self):
            self.headers = self

        def get_all(self, name, default=None):
            return ["application/json"] if name == "Content-Type" else default

        def get_content_type(self):
            return "application/json"

        def get(self, name, default=None):
            return "identity" if name == "Content-Encoding" else default

        def read(self, n):
            return b""

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    ticks = iter([0.0, 999.0])
    with trial_diagnostics() as diag:
        monkeypatch.setattr(primary_mod, "monotonic", lambda: next(ticks))
        monkeypatch.setattr(
            primary_mod, "HTTPSConnection", lambda *a, **kw: _FakeConn(response=_TimeoutResp())
        )
        with pytest.raises(Invalid):
            safe_get(CURVE, (CURVE,))
        assert diag.resolve_failure_detail() == "TRANSPORT"


def test_worker_exception_logging_no_double_emit_and_no_scheduled_creation(
    monkeypatch, captured_logs
):
    with mock_aws():
        client = fixture_client()
        daily_ledger = OperationsLedger("daily")
        store = Store(client, daily_ledger)
        client.create_table(
            TableName=daily_ledger.table,
            KeySchema=[
                dict(AttributeName="pk", KeyType="HASH"),
                dict(AttributeName="sk", KeyType="RANGE"),
            ],
            AttributeDefinitions=[dict(AttributeName=k, AttributeType="S") for k in ("pk", "sk")],
            BillingMode="PAY_PER_REQUEST",
        )
        now = datetime(2027, 2, 7, 18, 0, tzinfo=JST)
        store.commit(
            dict(
                pk="SETUP",
                sk="READY",
                purpose="daily",
                grant="g",
                until=millis(now + timedelta(days=7)),
                limit=550000,
                discovery={},
            )
        )
        clock = FixtureClock(now)

        # Case 1: Failure inside SCHEDULED try-block stores safe reason and logs exactly once.
        def boom_tick(*args, **kwargs):
            raise RuntimeError(f"db boom {SECRET}") from ValueError(f"chained {SECRET}")

        monkeypatch.setattr(worker, "tick", boom_tick)
        monkeypatch.setattr(worker, "client", lambda name: client)
        monkeypatch.setattr(worker, "ledger", lambda: daily_ledger)
        monkeypatch.setattr(worker, "deadline", lambda: millis(now + timedelta(days=7)))
        monkeypatch.setattr(worker, "live", lambda: True)
        monkeypatch.setattr(worker, "Clock", lambda: clock)
        monkeypatch.setenv("LIVE_ENABLED", "true")
        monkeypatch.setenv("PURPOSE", "daily")
        monkeypatch.setenv("TABLE", daily_ledger.table)
        monkeypatch.setenv("UNTIL", (now + timedelta(days=7)).isoformat())
        monkeypatch.setattr(
            "pjt03.operations.worker.active",
            lambda st, n: Mock(
                purpose="daily",
                grant="g",
                excluded=frozenset(),
                until=millis(now + timedelta(days=7)),
            ),
        )
        monkeypatch.setattr(
            "pjt03.operations.worker.Store",
            lambda db, settings: Store(db, daily_ledger),
        )
        monkeypatch.setattr(
            "pjt03.operations.worker.scheduled_editorial",
            lambda st, n: __import__("contextlib").nullcontext(),
        )
        with pytest.raises(RuntimeError, match="OPERATIONS_JOB_FAILED"):
            worker.job(dict(scheduled_at=now.isoformat()), None)

        lines = _parse_lines(captured_logs)
        assert len(lines) == 1
        assert lines[0]["reason"] == "UNEXPECTED"
        assert lines[0]["error_type"] == "RuntimeError"
        assert lines[0]["module"].startswith("pjt03.")
        assert SECRET not in json.dumps(lines[0])
        (sched,) = store.query("SCHEDULED", "")
        assert sched["state"] == "FAILED"
        assert sched["reason"] == "UNEXPECTED"
        assert SECRET not in repr(sched)

        # Case 2: Failure before SCHEDULED creation emits 1 job log and creates no new SCHEDULED row.
        captured_logs.clear()
        with pytest.raises(RuntimeError, match="OPERATIONS_JOB_FAILED"):
            worker.job({"bad": SECRET}, None)
        lines2 = _parse_lines(captured_logs)
        assert len(lines2) == 1
        assert len(list(store.query("SCHEDULED", ""))) == 1
        assert SECRET not in json.dumps(lines2[0])

        # Case 3: Known Hold reason is preserved safely.
        captured_logs.clear()
        later = now + timedelta(minutes=15)
        clock.at = later
        monkeypatch.setattr(
            worker, "tick", lambda *a, **kw: (_ for _ in ()).throw(Hold("PERMISSION_DENIED"))
        )
        with pytest.raises(RuntimeError, match="OPERATIONS_JOB_FAILED"):
            worker.job(dict(scheduled_at=later.isoformat()), None)
        lines3 = _parse_lines(captured_logs)
        assert len(lines3) == 1
        assert lines3[0]["reason"] == "PERMISSION_DENIED"
        assert "error_type" not in lines3[0]


def test_format_log_line_drops_optional_fields_and_sanitizes():
    line = format_log_line(
        {
            "timestamp": "2027-02-07T09:00:00Z",
            "purpose": "daily",
            "target_day": "2027-02-08",
            "stage": "fetch",
            "source_id": "hf_hub",
            "status": "INVALID_RESPONSE",
            "reason": "INVALID_RESPONSE",
            "detail": f"NOT_ALLOWED_{SECRET}",
            "attempt_no": True,  # bool must be rejected
            "elapsed_ms": -5,  # negative must be rejected
            "extra_secret": SECRET,
            "module": f"evil.{SECRET}",
        }
    )
    assert len((line + "\n").encode("utf-8")) <= LOG_MAX_BYTES
    obj = json.loads(line)
    assert "detail" not in obj
    assert "attempt_no" not in obj
    assert "elapsed_ms" not in obj
    assert "extra_secret" not in obj
    assert "module" not in obj
    assert SECRET not in line
    assert safe_elapsed_ms(float("nan")) is None
    assert safe_elapsed_ms(True) is None
    assert safe_elapsed_ms(10.0, 9.0) is None
    assert safe_elapsed_ms(10.0, 10.25) == 250

    # Verify strict 1,024-byte cap even with very long identifier values.
    oversized = format_log_line(
        {
            "timestamp": "2027-02-07T09:00:00Z",
            "purpose": "daily",
            "target_day": "2027-02-08",
            "stage": "job",
            "source_id": "arxiv",
            "status": "FAILED",
            "reason": "UNEXPECTED",
            "detail": "UNCLASSIFIED",
            "attempt_no": 10**500,
            "elapsed_ms": 10**500,
            "error_type": "E" * 64,
            "module": "pjt03." + "m" * 120,
            "function": "f" * 64,
            "line": 10**500,
        }
    )
    assert len((oversized + "\n").encode("utf-8")) <= LOG_MAX_BYTES


def test_log_failure_never_changes_caller_outcome_or_writes(daily_store, monkeypatch):
    old_handlers = list(LOGGER.handlers)
    old_propagate = LOGGER.propagate
    LOGGER.handlers = [_ExplodingHandler()]
    LOGGER.propagate = False
    try:
        monkeypatch.setattr(HttpsFeed, "get", lambda self, s, h: Reply(503))
        with pytest.raises(HarvestError, match="TEMPORARY_FAILURE"):
            collect(daily_store, AT, purpose="daily", grant=GRANT)
        # Normal job exception log failure still raises OPERATIONS_JOB_FAILED.
        emit_job_exception_log(RuntimeError(SECRET), stage="job", purpose="daily")
        emit_fetch_log(
            source_id="arxiv", status="HELD", reason="TEMPORARY_FAILURE", detail="HTTP_STATUS"
        )
    finally:
        LOGGER.handlers = old_handlers
        LOGGER.propagate = old_propagate
    (attempt,) = daily_store.query(INBOX_PK, "TRY#")
    assert attempt["reason"] == "TEMPORARY_FAILURE"
    assert attempt["detail"] == "HTTP_STATUS"
    assert set(DETAIL_CODES) == {
        "REHEARSAL_NO_INPUT",
        "TRANSPORT",
        "HTTP_STATUS",
        "INVALID_FORMAT",
        "UNCLASSIFIED",
    }


def test_store_commit_count_unchanged_and_old_new_read_compatibility(
    discovery_store, captured_logs
):
    # Legacy row without detail/elapsed_ms must remain readable by board/source_outcomes.
    legacy = dict(
        source_outcomes={
            "durability": dict(status="HELD", count=None, reason="INVALID_RESPONSE"),
            "hf_hub": dict(
                status="HELD",
                count=None,
                reason="INVALID_RESPONSE",
                detail="HTTP_STATUS",
                elapsed_ms=12,
            ),
        }
    )
    displayed = display_source_outcomes(legacy)
    assert displayed is not None
    assert all("detail" not in row and "elapsed_ms" not in row for row in displayed)

    # Confirm zero extra store.commit calls on fetch trial (reserve + final = 2).
    commits = []
    orig_commit = discovery_store.commit

    def spy_commit(*args, **kwargs):
        commits.append(args)
        return orig_commit(*args, **kwargs)

    discovery_store.commit = spy_commit
    policy = next(p for p in POLICIES if p.route == "durability")
    runs = Runs(discovery_store, FixtureClock(NOW), DAY, "g", get=lambda u, a, **kw: b"{bad")
    runs.discover(policy, "releases")
    assert len(commits) == 2

    # Trial diagnostics do not leak across consecutive attempts.
    with trial_diagnostics() as d1:
        record_detail("TRANSPORT")
        assert d1.resolve_failure_detail() == "TRANSPORT"
    with trial_diagnostics() as d2:
        assert d2.resolve_failure_detail() == "UNCLASSIFIED"

    # Confirm HTTP/urllib debug logging is not enabled.
    assert logging.getLogger("http.client").getEffectiveLevel() > logging.DEBUG
    assert logging.getLogger("urllib3").getEffectiveLevel() > logging.DEBUG
    assert not any(k in repr(board.project) for k in ("SECRET_CANARY",))


def test_real_shared_io_transport_rehearsal_and_explicit_503(
    daily_store, discovery_store, captured_logs, monkeypatch
):
    from pjt03.collection.materials import ALLOWED_LIVE_FEED_URL

    # Minimal stub store/clock matching shared_io.Transport.check() contract.
    stub_store = Mock(check=lambda: None, expires=AT.timestamp() + 3600, session_until=None)
    stub_clock = Mock(now=lambda: AT)

    # 1. arXiv with inputs=None via real Transport -> REHEARSAL_NO_INPUT.
    with shared_io.isolated(stub_store, stub_clock, None):
        with pytest.raises(HarvestError, match="TEMPORARY_FAILURE"):
            collect(daily_store, AT, purpose="daily", grant=GRANT)
    assert list(daily_store.query(INBOX_PK, "TRY#"))[-1]["detail"] == "REHEARSAL_NO_INPUT"

    # 2. arXiv with explicit Reply(503) in Inputs.feeds -> HTTP_STATUS (not REHEARSAL_NO_INPUT).
    explicit_503 = shared_io.Inputs(
        as_of=AT - timedelta(minutes=1),
        until=AT + timedelta(hours=2),
        feeds={ALLOWED_LIVE_FEED_URL: Reply(503)},
    )
    stub_store.run = Mock(clock=stub_clock)
    with shared_io.isolated(stub_store, stub_clock, explicit_503):
        with pytest.raises(HarvestError, match="TEMPORARY_FAILURE"):
            collect(daily_store, AT + timedelta(minutes=15), purpose="daily", grant=GRANT)
    assert list(daily_store.query(INBOX_PK, "TRY#"))[-1]["detail"] == "HTTP_STATUS"

    # 3. Durability Curve & HF Hub with missing document URL via real Transport -> REHEARSAL_NO_INPUT.
    empty_inputs = shared_io.Inputs(
        as_of=NOW - timedelta(minutes=1),
        until=NOW + timedelta(hours=2),
        documents={},
    )
    disc_stub = Mock(
        check=lambda: None,
        expires=NOW.timestamp() + 3600,
        session_until=None,
        run=Mock(clock=FixtureClock(NOW)),
    )
    for route, slot in (("durability", "releases"), ("hf_hub", "createdAt")):
        policy = next(p for p in POLICIES if p.route == route)
        runs = Runs(discovery_store, FixtureClock(NOW), DAY, "g", get=safe_get)
        with shared_io.isolated(disc_stub, FixtureClock(NOW), empty_inputs):
            runs.discover(policy, slot)
        row = discovery_store.get(runs.partition(route), "RUN#" + slot)
        assert row["detail"] == "REHEARSAL_NO_INPUT"


def test_discovery_safe_get_real_http_503_and_oserror_and_deep_json(
    discovery_store, captured_logs, monkeypatch
):
    from http.client import HTTPException

    import pjt03.discovery.primary as primary_mod

    class _Status503Resp:
        status = 503
        headers = {"Retry-After": "60"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    # Real safe_get non-200 HTTP 503 -> HTTP_STATUS.
    monkeypatch.setattr(
        primary_mod, "HTTPSConnection", lambda *a, **kw: _FakeConn(response=_Status503Resp())
    )
    p_dur = next(p for p in POLICIES if p.route == "durability")
    runs_503 = Runs(discovery_store, FixtureClock(NOW), DAY, "g", get=safe_get)
    res_503 = runs_503.discover(p_dur, "releases")
    assert res_503.status == "HELD"
    assert (
        discovery_store.get(runs_503.partition("durability"), "RUN#releases")["detail"]
        == "HTTP_STATUS"
    )

    # Real safe_get HTTPException -> TRANSPORT.
    monkeypatch.setattr(
        primary_mod,
        "HTTPSConnection",
        lambda *a, **kw: _FakeConn(connect_exc=HTTPException(f"conn reset {SECRET}")),
    )
    p_hf = next(p for p in POLICIES if p.route == "hf_hub")
    runs_tx = Runs(discovery_store, FixtureClock(NOW), DAY, "g", get=safe_get)
    res_tx = runs_tx.discover(p_hf, "createdAt")
    assert res_tx.status == "INVALID_RESPONSE"
    assert (
        discovery_store.get(runs_tx.partition("hf_hub"), "RUN#createdAt")["detail"] == "TRANSPORT"
    )

    # Explicit RecursionError from runs.json.loads -> INVALID_FORMAT (Nit 1).
    from types import SimpleNamespace

    import pjt03.discovery.runs as runs_mod

    recursion_calls = 0

    def fail_loads(_raw):
        nonlocal recursion_calls
        recursion_calls += 1
        raise RecursionError(f"maximum recursion depth exceeded {SECRET}")

    runs_rec = Runs(discovery_store, FixtureClock(NOW), DAY, "g", get=lambda u, a, **kw: b"[]")
    before_rec_logs = len(captured_logs)
    with monkeypatch.context() as mp:
        mp.setattr(runs_mod, "json", SimpleNamespace(loads=fail_loads))
        res_rec = runs_rec.discover(p_hf, "trendingScore")
    assert recursion_calls == 1
    assert res_rec.status == "INVALID_RESPONSE"
    rec_row = discovery_store.get(runs_rec.partition("hf_hub"), "RUN#trendingScore")
    assert rec_row["status"] == "INVALID_RESPONSE"
    assert rec_row["reason"] == "INVALID_RESPONSE"
    assert rec_row["detail"] == "INVALID_FORMAT"
    rec_lines = _parse_lines(captured_logs[before_rec_logs:])
    assert len(rec_lines) == 1
    assert rec_lines[0]["status"] == "INVALID_RESPONSE"
    assert rec_lines[0]["reason"] == "INVALID_RESPONSE"
    assert rec_lines[0]["detail"] == "INVALID_FORMAT"
    assert SECRET not in json.dumps(_parse_lines(captured_logs))


def test_inbox_check_active_recovery_and_commit_count_invariance(
    daily_store, captured_logs, monkeypatch
):
    # Expired active attempt recovered by _check_active -> detail=UNCLASSIFIED, no elapsed_ms, 1 log line.
    day = AT.date().isoformat()
    run_row = dict(
        pk=INBOX_PK,
        sk="RUN#" + day,
        day=day,
        purpose="daily",
        grant=GRANT,
        status="CALLING",
        owner="dead-worker",
        lease_until=millis(AT) - 1000,
        attempt_no=1,
        attempt_key=f"TRY#{day}#1",
    )
    try_row = dict(pk=INBOX_PK, sk=f"TRY#{day}#1", started_at=millis(AT) - 5000, status="RESERVED")
    state_row = dict(
        pk=INBOX_PK,
        sk="STATE",
        active="RUN#" + day,
        lease_until=millis(AT) - 1000,
        next_allowed_at=0,
    )
    daily_store.commit(state_row, run_row, try_row)
    commits = []
    orig_commit = daily_store.commit
    daily_store.commit = lambda *a, **kw: (commits.append(a), orig_commit(*a, **kw))[1]
    with pytest.raises(HarvestError, match="OUTCOME_UNKNOWN") as exc_info:
        _check_active(daily_store, daily_store.get(INBOX_PK, "STATE"), millis(AT), day)
    assert exc_info.value.block is True
    assert len(commits) == 1
    recovered = daily_store.get(INBOX_PK, f"TRY#{day}#1")
    assert recovered["status"] == "UNKNOWN"
    assert recovered["reason"] == "OUTCOME_UNKNOWN"
    assert recovered["detail"] == "UNCLASSIFIED"
    assert "elapsed_ms" not in recovered
    recovered_run = daily_store.get(INBOX_PK, "RUN#" + day)
    assert recovered_run["status"] == "FAILED"
    assert recovered_run["reason"] == "OUTCOME_UNKNOWN"
    recovered_state = daily_store.get(INBOX_PK, "STATE")
    assert recovered_state["active"] == ""
    assert recovered_state["blocked"] is True
    assert recovered_state["blocked_reason"] == "OUTCOME_UNKNOWN"
    lines = _parse_lines(captured_logs)
    assert len(lines) == 1
    assert lines[0]["detail"] == "UNCLASSIFIED"
    assert "elapsed_ms" not in lines[0]


@pytest.mark.parametrize("same_day", [True, False])
def test_inbox_check_active_candidate_received_branch_and_commit_count(
    same_day, captured_logs, monkeypatch
):
    # candidate + RECEIVED branch: same-day raises STORE_UNAVAILABLE (block=False), prior day returns None.
    monkeypatch.setattr(DailyLedger, "fetch_enabled", False)
    day = AT.date().isoformat()
    run_day = day if same_day else (AT.date() - timedelta(days=1)).isoformat()
    with mock_aws():
        client = fixture_client()
        store = Store(client, DailyLedger("candidate"))
        create_fixture_table(client, store.table)
        run_row = dict(
            pk=INBOX_PK,
            sk="RUN#" + run_day,
            day=run_day,
            purpose="candidate",
            grant=GRANT,
            status="CALLING",
            owner="dead-worker",
            lease_until=millis(AT) - 1000,
            attempt_no=1,
            attempt_key=f"TRY#{run_day}#1",
        )
        try_row = dict(
            pk=INBOX_PK,
            sk=f"TRY#{run_day}#1",
            started_at=millis(AT) - 5000,
            status="RECEIVED",
        )
        state_row = dict(
            pk=INBOX_PK,
            sk="STATE",
            active="RUN#" + run_day,
            lease_until=millis(AT) - 1000,
            next_allowed_at=0,
        )
        store.commit(state_row, run_row, try_row)
        commits = []
        orig_commit = store.commit
        store.commit = lambda *a, **kw: (commits.append(a), orig_commit(*a, **kw))[1]
        if same_day:
            with pytest.raises(HarvestError, match="STORE_UNAVAILABLE") as exc_info:
                _check_active(store, store.get(INBOX_PK, "STATE"), millis(AT), day)
            assert exc_info.value.block is False
        else:
            assert _check_active(store, store.get(INBOX_PK, "STATE"), millis(AT), day) is None
        assert len(commits) == 1
        recovered = store.get(INBOX_PK, f"TRY#{run_day}#1")
        assert recovered["status"] == "SETTLED"
        assert recovered["reason"] == "STORE_UNAVAILABLE"
        assert recovered["detail"] == "UNCLASSIFIED"
        assert "elapsed_ms" not in recovered
        recovered_run = store.get(INBOX_PK, "RUN#" + run_day)
        assert recovered_run["status"] == "FAILED"
        assert recovered_run["reason"] == "STORE_UNAVAILABLE"
        assert recovered_run["retry_at"] == 0
        recovered_state = store.get(INBOX_PK, "STATE")
        assert recovered_state["active"] == ""
        assert not recovered_state.get("blocked")
    lines = _parse_lines(captured_logs)
    assert len(lines) == 1
    assert lines[0]["purpose"] == "candidate"
    assert lines[0]["target_day"] == run_day
    assert lines[0]["source_id"] == "arxiv"
    assert lines[0]["status"] == "SETTLED"
    assert lines[0]["reason"] == "STORE_UNAVAILABLE"
    assert lines[0]["detail"] == "UNCLASSIFIED"
    assert "elapsed_ms" not in lines[0]


def test_arxiv_commit_count_unchanged_on_failure(daily_store, captured_logs, monkeypatch):
    # Commit count on fresh daily arXiv failure must stay 2 (reserve + finish_error).
    commits = []
    orig = daily_store.commit
    daily_store.commit = lambda *a, **kw: (commits.append(a), orig(*a, **kw))[1]
    monkeypatch.setattr(HttpsFeed, "get", lambda self, s, h: Reply(503))
    with pytest.raises(HarvestError, match="TEMPORARY_FAILURE"):
        collect(daily_store, AT, purpose="daily", grant=GRANT)
    assert len(commits) == 2


def test_worker_safe_reasons_morning_lane_final_commit_and_log_failure(monkeypatch, captured_logs):
    with mock_aws():
        client = fixture_client()
        daily_ledger = OperationsLedger("daily")
        store = Store(client, daily_ledger)
        client.create_table(
            TableName=daily_ledger.table,
            KeySchema=[
                dict(AttributeName="pk", KeyType="HASH"),
                dict(AttributeName="sk", KeyType="RANGE"),
            ],
            AttributeDefinitions=[dict(AttributeName=k, AttributeType="S") for k in ("pk", "sk")],
            BillingMode="PAY_PER_REQUEST",
        )
        now = datetime(2027, 2, 7, 18, 0, tzinfo=JST)
        store.commit(
            dict(
                pk="SETUP",
                sk="READY",
                purpose="daily",
                grant="g",
                until=millis(now + timedelta(days=7)),
                limit=550000,
                discovery={},
            )
        )
        clock = FixtureClock(now)
        monkeypatch.setattr(worker, "client", lambda name: client)
        monkeypatch.setattr(worker, "ledger", lambda: daily_ledger)
        monkeypatch.setattr(worker, "deadline", lambda: millis(now + timedelta(days=7)))
        monkeypatch.setattr(worker, "live", lambda: True)
        monkeypatch.setattr(worker, "Clock", lambda: clock)
        monkeypatch.setenv("LIVE_ENABLED", "true")
        monkeypatch.setenv("PURPOSE", "daily")
        monkeypatch.setattr(
            "pjt03.operations.worker.active",
            lambda st, n: Mock(
                purpose="daily",
                grant="g",
                excluded=frozenset(),
                until=millis(now + timedelta(days=7)),
            ),
        )
        monkeypatch.setattr(
            "pjt03.operations.worker.Store",
            lambda db, settings: Store(db, daily_ledger),
        )
        monkeypatch.setattr(
            "pjt03.operations.worker.scheduled_editorial",
            lambda st, n: __import__("contextlib").nullcontext(),
        )

        # S2: ConfigError, Hold("EVIDENCE_CHANGED"), Hold() keep fixed codes instead of UNEXPECTED.
        for offset, exc_obj, expected_reason in (
            (0, ConfigError("PURPOSE_DENIED"), "PURPOSE_DENIED"),
            (15, Hold("EVIDENCE_CHANGED"), "EVIDENCE_CHANGED"),
            (30, Hold(), "INVALID_OUTPUT"),
        ):
            captured_logs.clear()
            slot_time = now + timedelta(minutes=offset)
            clock.at = slot_time
            monkeypatch.setattr(
                worker, "tick", lambda *a, _e=exc_obj, **kw: (_ for _ in ()).throw(_e)
            )
            with pytest.raises(RuntimeError, match="OPERATIONS_JOB_FAILED"):
                worker.job(dict(scheduled_at=slot_time.isoformat()), None)
            lines = _parse_lines(captured_logs)
            assert len(lines) == 1
            assert lines[0]["reason"] == expected_reason
            assert "error_type" not in lines[0]

        # N4: morning lane exception emits 1 log line with stage="morning".
        captured_logs.clear()
        morning_at = datetime(2027, 2, 8, 7, 0, tzinfo=JST)
        clock.at = morning_at
        monkeypatch.setattr(
            worker, "publish", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError(SECRET))
        )
        with pytest.raises(RuntimeError, match="OPERATIONS_JOB_FAILED"):
            worker.morning(dict(scheduled_at=morning_at.isoformat()), None)
        lines = _parse_lines(captured_logs)
        assert len(lines) == 1
        assert lines[0]["stage"] == "morning"
        assert lines[0]["reason"] == "UNEXPECTED"
        assert SECRET not in json.dumps(lines[0])

        # N4: exploding log handler across worker.job still raises OPERATIONS_JOB_FAILED.
        old_h = list(LOGGER.handlers)
        LOGGER.handlers = [_ExplodingHandler()]
        try:
            slot_next = now + timedelta(minutes=45)
            clock.at = slot_next
            monkeypatch.setattr(
                worker, "tick", lambda *a, **kw: (_ for _ in ()).throw(Hold("PERMISSION_DENIED"))
            )
            with pytest.raises(RuntimeError, match="OPERATIONS_JOB_FAILED"):
                worker.job(dict(scheduled_at=slot_next.isoformat()), None)
        finally:
            LOGGER.handlers = old_h

        # N4: final store.commit(row) failure in worker.execute emits 1 log line and raises OPERATIONS_JOB_FAILED.
        captured_logs.clear()
        final_slot = now + timedelta(minutes=60)
        clock.at = final_slot
        orig_commit = Store.commit

        def fail_scheduled_final(self, *rows, **kw):
            if rows and rows[0].get("pk") == "SCHEDULED" and rows[0].get("state") == "DONE":
                raise RuntimeError(f"commit failed {SECRET}")
            return orig_commit(self, *rows, **kw)

        monkeypatch.setattr(Store, "commit", fail_scheduled_final)
        monkeypatch.setattr(worker, "tick", lambda *a, **kw: {"state": "DONE"})
        with pytest.raises(RuntimeError, match="OPERATIONS_JOB_FAILED"):
            worker.job(dict(scheduled_at=final_slot.isoformat()), None)
        lines = _parse_lines(captured_logs)
        assert len(lines) == 1
        assert lines[0]["reason"] == "UNEXPECTED"
        assert SECRET not in json.dumps(lines[0])
        monkeypatch.setattr(Store, "commit", orig_commit)


def test_discovery_log_failure_preserves_outcome(discovery_store):
    old_h = list(LOGGER.handlers)
    LOGGER.handlers = [_ExplodingHandler()]
    try:
        pol = next(p for p in POLICIES if p.route == "durability")
        runs = Runs(discovery_store, FixtureClock(NOW), DAY, "g", get=lambda u, a, **kw: b"{bad")
        res = runs.discover(pol, "releases")
        assert res.status == "INVALID_RESPONSE"
        assert (
            discovery_store.get(runs.partition("durability"), "RUN#releases")["detail"]
            == "INVALID_FORMAT"
        )
    finally:
        LOGGER.handlers = old_h


class _NoExpiryStore:
    def __init__(self, *, run_clock: FixtureClock, session_until: datetime, expires: int):
        from types import SimpleNamespace

        self.run = SimpleNamespace(clock=run_clock)
        self.session_until = session_until
        self.expires = expires
        self.check_calls = 0

    def check(self) -> None:
        self.check_calls += 1


@pytest.mark.parametrize("limiting_deadline", ["material_until", "session_until"])
@pytest.mark.parametrize("channel", ["feed", "document"])
@pytest.mark.parametrize(
    "timing,offset_seconds",
    [("before", -1), ("at", 0), ("after", 1)],
    ids=["before", "at", "after"],
)
def test_shared_io_expiry_beats_rehearsal_no_input_for_empty_inputs(
    limiting_deadline, channel, timing, offset_seconds
):
    from types import SimpleNamespace

    as_of = datetime(2027, 2, 7, 11, 0, 0, tzinfo=JST)
    shortest = datetime(2027, 2, 7, 12, 0, 0, tzinfo=JST)
    now = shortest + timedelta(seconds=offset_seconds)
    other_deadline = shortest + timedelta(hours=2)
    inputs_until = shortest + timedelta(hours=3)
    retention_until = shortest + timedelta(hours=4)
    send_until = shortest + timedelta(hours=5)
    store_expires = int((shortest + timedelta(hours=6)).timestamp())

    if limiting_deadline == "material_until":
        material_until = shortest
        session_until = other_deadline
    else:
        session_until = shortest
        material_until = other_deadline

    transport_clock = FixtureClock(now)
    run_clock = FixtureClock(now)
    store = _NoExpiryStore(
        run_clock=run_clock,
        session_until=session_until,
        expires=store_expires,
    )
    inputs = shared_io.Inputs(
        as_of=as_of,
        until=inputs_until,
        feeds={},
        documents={},
        material_until=material_until,
        send_until=send_until,
        retention_until=retention_until,
    )
    transport = shared_io.Transport(store, transport_clock, inputs)

    assert transport_clock.now() == run_clock.now() == now
    assert now.astimezone(JST).date() == as_of.astimezone(JST).date()
    assert utc(as_of) <= utc(now)
    expected_deadline = utc(shortest)
    assert transport.material_deadline() == expected_deadline
    for later in (
        other_deadline,
        inputs_until,
        retention_until,
        send_until,
        datetime.fromtimestamp(store.expires, UTC),
    ):
        assert utc(later) > expected_deadline

    source = SimpleNamespace(feed_url="https://example.invalid/feed.xml")
    doc_url = "https://example.invalid/doc.json"

    with trial_diagnostics() as diag:
        if timing == "before":
            result = transport.feed(source) if channel == "feed" else transport.document(doc_url)
            if channel == "feed":
                assert isinstance(result, Reply)
                assert result.status == 503
            else:
                assert result is None
            assert diag._code == "REHEARSAL_NO_INPUT"
            assert diag._conflict is False
            assert diag.is_rehearsal_missing() is True
            assert diag.resolve_failure_detail() == "REHEARSAL_NO_INPUT"
        else:
            with pytest.raises(Hold) as exc_info:
                if channel == "feed":
                    transport.feed(source)
                else:
                    transport.document(doc_url)
            assert exc_info.value.reason == "PERMISSION_CHANGED"
            assert diag._code is None
            assert diag._conflict is False
            assert diag.is_rehearsal_missing() is False

    assert store.check_calls == 1
