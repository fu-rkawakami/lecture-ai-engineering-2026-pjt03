"""Regression tests for T05. Times are Japan local time at the transport boundary."""

import errno
import socket
import ssl
from datetime import datetime

import pytest

from pjt03.adapters.feed_http import Reply, network_failure
from pjt03.common.clock import JST, millis
from pjt03.run_control.policy import Failure, can_retry, http_failure, next_tick, retry_after_ms

HOURS = (0, 6, 12, 18)
START = datetime(2026, 12, 29, 0, tzinfo=JST)
DAY = 86400


@pytest.mark.parametrize("status", [401, 403, 451, 301, 307, 404, 410, 501])
def test_stop_until_manual_review(make_run, status):
    r = make_run(Reply(status))
    assert r.tick().status == "FAILED"
    assert r.state()["blocked"] is True
    assert r.tick(DAY).status == "BLOCKED"
    assert len(r.transport.requests) == 1


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
def test_transient_status(status):
    failure = http_failure(status)
    assert failure.temporary and not failure.block


@pytest.mark.parametrize(
    "err",
    [
        socket.gaierror(),
        ConnectionRefusedError(),
        TimeoutError(),
        OSError(errno.ENETUNREACH, "down"),
        OSError(errno.ENETDOWN, "offline"),
    ],
)
def test_network_failures_before_send(err):
    failure = network_failure(err, False)
    assert failure.temporary and not failure.block and not failure.unknown


def test_certificate_and_read_timeout():
    assert network_failure(ssl.SSLCertVerificationError(), False).block
    assert network_failure(TimeoutError(), True).unknown


def test_three_attempt_cap(make_run):
    r = make_run(Reply(503), Reply(503), Reply(503))
    assert r.tick().status == "WAITING"
    assert r.tick(1).reason == "TOO_EARLY"
    assert r.tick(899).attempt_no == 2
    assert r.tick(900).reason == "RETRY_LIMIT"
    assert r.tick(900).status == "FAILED"
    assert len(r.transport.requests) == 3
    assert not r.state().get("blocked")


def test_attempt_ledger_survives_timeout(make_run, xml):
    r = make_run(Failure("OUTCOME_UNKNOWN", temporary=True, unknown=True), Reply(200, xml))
    t = r.tick()
    assert t.status == "WAITING"
    s = r.tick(900)
    assert s.status == "DONE" and s.attempt_no == 2
    tries = list(r.store.query("JOB#fixture#" + s.slot_id, "TRY#"))
    assert [a["status"] for a in tries] == ["UNKNOWN", "SETTLED"]


def test_unknown_when_owner_disappears(make_run, monkeypatch):
    r = make_run()

    def crash(*args):
        raise RuntimeError()

    with monkeypatch.context() as m:
        m.setattr(r.transport, "get", crash)
        with pytest.raises(RuntimeError):
            r.tick()
    assert r.tick(779).reason == "LEASE_BUSY"
    assert r.tick(1).reason == "OUTCOME_UNKNOWN"
    assert r.tick(120).attempt_no == 2
    assert len(r.transport.requests) == 1


def test_earliest_acceptable_deadline():
    base = millis(START)
    assert retry_after_ms("22560", base) == retry_after_ms("Mon, 28 Dec 2026 21:16:00 GMT", base)
    assert next_tick(base, base + 22560000) == base + 23400000
    assert can_retry(base + 14400000, 7200000, base + 21600000, base + 21600000)
    assert not can_retry(base + 14400001, 7200000, base + 21600000, base + 21600000)


def test_retry_after_crossing_slot(make_run, xml):
    r = make_run(
        Reply(429, headers={"Retry-After": "22560"}), Reply(200, xml), at=START, hours=HOURS
    )
    old = r.tick()
    assert r.tick(21600).reason == "TOO_EARLY"
    assert r.record(old.slot_id)["status"] == "MISSED"
    assert r.tick(900).attempt_no == 0
    new = r.tick(900)
    assert new.status == "DONE" and new.attempt_no == 1
    assert len(r.transport.requests) == 2


@pytest.mark.parametrize(("lag", "count"), [(0, 3), (0.3, 2), (59, 2)])
def test_actual_start_times_make_the_third_try_optional(make_run, lag, count):
    r = make_run(*[Reply(503)] * 3, at=START, hours=HOURS, interval=7200)
    r.tick(lag)
    for _ in range(23):
        r.tick(900)
    assert len(r.transport.requests) == count
    if lag:
        tries = list(r.store.query("JOB#fixture#20261228T1500Z", "TRY#"))
        assert tries[1]["reserved_at"] - tries[0]["reserved_at"] == 8100000


def test_keep_next_slot_free(make_run, xml):
    r = make_run(Reply(503), Reply(503), Reply(200, xml), hours=HOURS, at=START, interval=9000)
    old = r.tick()
    assert r.tick(9000).attempt_no == 2
    assert r.tick(9000).reason == "TOO_EARLY"
    assert len(r.transport.requests) == 2
    assert r.tick(3600).status == "DONE"
    assert r.record(old.slot_id)["status"] == "MISSED"


def test_lost_slot_304_and_normal_recovery(make_run, xml):
    r = make_run(
        Reply(200, xml, {"ETag": "v1"}),
        Reply(503),
        Reply(304),
        Reply(200, xml),
        at=START,
        hours=HOURS,
    )
    r.tick()
    missed = r.tick(21600)
    assert r.tick(21600).reason == "INVALID_FEED"
    assert r.transport.requests[-1] == {}
    assert r.record(missed.slot_id)["status"] == "MISSED"
    assert r.state()["force_unconditional"]
    assert r.tick(21600).reason == "OK"
    assert r.transport.requests[-1] == {}
    assert "unobserved_since" not in r.state()
