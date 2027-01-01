"""Offline tests for the dedicated manual OpenAI job Lambda entry point."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from contextlib import closing
from datetime import date, datetime, timedelta
from unittest.mock import Mock

import pytest
from manual_case import begin, current, inputs
from test_daily_harvest import issue
from test_early_harvest import ir
from test_early_operations import isolated as isolated
from test_operations import env as env

from pjt03.adapters import models
from pjt03.common.clock import JST
from pjt03.common.config import Hold, OperationsLedger
from pjt03.daily.desk import Desk, minute
from pjt03.daily.inbox import collect
from pjt03.editorial.selection import ROOT
from pjt03.operations import discovery, manual, manual_job, runtime, shared_io, shared_run
from pjt03.run_control.costs import ROUTES

TOKEN = "a1b2" * 16
SECRET_VALUE = "sk-fixture-secret-value-0123456789abcdef"
SECRET_ARN = "arn:aws:secretsmanager:us-east-1:123456789012:secret:pjt03-course-editorial/openai-api-key-Ab12Cd"
START = datetime(2027, 1, 20, 12, tzinfo=JST)


class FakeContext:
    def __init__(self, remaining_ms: int = 800_000):
        self.remaining_ms = remaining_ms

    def get_remaining_time_in_millis(self) -> int:
        return self.remaining_ms


def _setup_env(monkeypatch, **overrides):
    monkeypatch.setenv("TABLE", OperationsLedger("early").table)
    monkeypatch.setenv("PURPOSE", "early")
    monkeypatch.setenv("MANUAL_ENABLED", "true")
    monkeypatch.setenv("LIVE_ENABLED", "false")
    monkeypatch.setenv("OWNER_SUB", "owner")
    monkeypatch.setenv("OPENAI_SECRET_ARN", SECRET_ARN)
    for k, v in overrides.items():
        if v is None:
            monkeypatch.delenv(k, raising=False)
        else:
            monkeypatch.setenv(k, v)


def _seed_send_row(base, run, *, token=TOKEN, send_until=None, **overrides):
    if send_until is None:
        send_until = int((run.clock.now() + timedelta(hours=1)).timestamp())
    row = dict(
        pk="MANUAL#SETUP",
        sk="SEND",
        token_hash=hashlib.sha256(token.encode()).hexdigest(),
        run_id=run.marker["run_id"],
        marker_revision=run.marker["revision"],
        owner_revision=run.check()["revision"],
        manual_now=run.marker["manual_now"],
        send_until=send_until,
        expires_at=send_until,
    )
    if existing := base.get("MANUAL#SETUP", "SEND"):
        row["revision"] = existing["revision"]
    row.update(overrides)
    base.commit(row)
    return row


def _prepare_run(isolated, monkeypatch, *, sim_hour=18, sim_minute=3, prepare_sources=True):
    base, clock = isolated
    clock.at = START
    _setup_env(monkeypatch)
    run = begin(isolated, monkeypatch, day=date(2027, 1, 20))
    if prepare_sources:
        shared_run.move(run, minute(run.day, 16))
        run = current(isolated)
        store, sim, permit = shared_run.session(run)
        due = run.day + timedelta(days=1)
        desk = Desk(store, sim, permit)
        sample = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_text())[0]
        batch = inputs(
            run,
            feeds={
                "https://rss.arxiv.org/rss/cs.IR": issue(
                    ir(at=sim.now(), title=sample["title"], abstract=" ".join(sample["facts"])),
                    at=sim.now(),
                )
            },
            send=None,
            send_until=None,
        )
        with shared_io.isolated(store, sim, batch):
            discovery.discover(
                desk,
                due,
                lambda: collect(store, sim.now(), purpose="early", grant=permit.grant),
            )
    shared_run.move(run, minute(run.day, sim_hour, sim_minute))
    return current(isolated)


def _mock_secret(monkeypatch, value=SECRET_VALUE):
    sm = Mock()
    sm.get_secret_value.return_value = {"SecretString": value}
    sm.close = Mock()
    orig_client = runtime.client

    def fake_client(service):
        if service == "secretsmanager":
            return sm
        return orig_client(service)

    monkeypatch.setattr(runtime, "client", fake_client)
    return sm


def _openai_reply(payload_bytes: bytes, route) -> models.WireReply:
    sample = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_text())[0]
    req = json.loads(payload_bytes)
    user_data = json.loads(req["input"][1]["content"])
    stage = (
        next(k for k in ("select", "check") if ROUTES[k] == route)
        if route in (ROUTES["select"], ROUTES["check"])
        else ("article" if "selection" in user_data else "question")
    )
    result = sample["responses"][stage]
    if stage == "select" and "topics" not in user_data:
        result = {k: v for k, v in result.items() if k not in ("related", "topic", "nearest_topic")}
    if stage == "check":
        result = dict(result, reference=user_data["reference"])
    body = dict(
        object="response",
        status="completed",
        model=route.model,
        output=[
            dict(
                type="message",
                role="assistant",
                status="completed",
                content=[dict(type="output_text", text=json.dumps(result, ensure_ascii=False))],
            )
        ],
        usage=dict(
            input_tokens=100,
            output_tokens=50,
            total_tokens=150,
            input_tokens_details=dict(cached_tokens=0),
            output_tokens_details=dict(reasoning_tokens=10),
        ),
    )
    return models.WireReply(200, body)


def test_manual_job_success_and_duplicate_no_resend(isolated, monkeypatch):
    base, clock = isolated
    run = _prepare_run(isolated, monkeypatch)
    _seed_send_row(base, run)
    sm = _mock_secret(monkeypatch)
    sent = []

    def fake_direct(route, headers, payload, factory, *, diagnose=False, timeout_s=None):
        assert headers["Authorization"] == f"Bearer {SECRET_VALUE}"
        assert timeout_s is not None and 0 < timeout_s <= 130.0
        sent.append(route)
        return _openai_reply(payload, route)

    monkeypatch.setattr(models, "_send_http_direct", fake_direct)
    res = manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())
    assert set(res) == {"state", "reason"}
    assert res["state"] in ("DONE", "PARTIAL")
    assert sent
    sm.get_secret_value.assert_called_once_with(SecretId=SECRET_ARN, VersionStage="AWSCURRENT")
    # Calling again on the finished NIGHT must not resend or re-fetch secret.
    sent_count = len(sent)
    res2 = manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())
    assert res2["state"] == res["state"]
    assert len(sent) == sent_count


@pytest.mark.parametrize(
    "bad_event",
    [
        None,
        {},
        {"token": TOKEN, "extra": 1},
        {"token": TOKEN.upper()},
        {"token": TOKEN[:-1]},
        {"token": 123},
    ],
)
def test_manual_job_rejects_bad_event(isolated, monkeypatch, bad_event):
    base, clock = isolated
    run = _prepare_run(isolated, monkeypatch)
    _seed_send_row(base, run)
    with pytest.raises(Exception, match="INVALID_ARGS"):
        manual_job.execute(base, clock, bad_event, FakeContext())


@pytest.mark.parametrize(
    "env_change",
    [
        {"LIVE_ENABLED": "true"},
        {"MANUAL_ENABLED": "false"},
        {"PURPOSE": "daily"},
        {"OWNER_SUB": ""},
        {"OPENAI_SECRET_ARN": "arn:aws:secretsmanager:us-east-1:123456789012:secret:other-123456"},
        {"TABLE": "wrong-table"},
    ],
)
def test_manual_job_rejects_bad_env(isolated, monkeypatch, env_change):
    base, clock = isolated
    run = _prepare_run(isolated, monkeypatch)
    _seed_send_row(base, run)
    _setup_env(monkeypatch, **env_change)
    with pytest.raises(Hold):
        manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())


def test_manual_job_rejects_send_row_mismatches_and_boundaries(isolated, monkeypatch):
    base, clock = isolated
    run = _prepare_run(isolated, monkeypatch)
    _mock_secret(monkeypatch)
    monkeypatch.setattr(models, "_send_http_direct", lambda *a, **k: pytest.fail("must not send"))

    # Wrong token.
    _seed_send_row(base, run)
    with pytest.raises(Exception, match="PERMISSION_DENIED"):
        manual_job.execute(base, clock, {"token": "b" * 64}, FakeContext())

    # Mismatched run_id / marker_revision / owner_revision / manual_now / expires_at.
    owner_rev = run.check()["revision"]
    for change in (
        {"run_id": "f" * 32},
        {"marker_revision": 999},
        {"owner_revision": 999},
        {"manual_now": "2027-01-20T18:04:00+09:00"},
        {"expires_at": int((clock.now() + timedelta(hours=2)).timestamp())},
    ):
        existing = base.get(*manual_job.SEND_KEY)
        base.commit(dict(existing, **change))
        with pytest.raises(Exception, match="PERMISSION_CHANGED"):
            manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())

    # Remaining <= 190s rejected.
    soon = int((clock.now() + timedelta(seconds=190)).timestamp())
    _seed_send_row(base, run, send_until=soon)
    with pytest.raises(Exception, match="PERMISSION_CHANGED"):
        manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())

    # Next JST day rejected.
    next_day = int((clock.now().replace(hour=0, minute=0) + timedelta(days=1, hours=1)).timestamp())
    _seed_send_row(base, run, send_until=next_day)
    with pytest.raises(Exception, match="PERMISSION_CHANGED"):
        manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())

    # Missing owner_revision rejected.
    _seed_send_row(base, run, owner_revision=None)
    with pytest.raises(Exception, match="PERMISSION_CHANGED"):
        manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())

    # Lambda remaining time <= 190s returns WAITING / TIME_SLICE without sending.
    _seed_send_row(base, run)
    res = manual_job.execute(base, clock, {"token": TOKEN}, FakeContext(190_000))
    assert res == {"state": "WAITING", "reason": "TIME_SLICE"}

    # Stop -> resume bumps OWNER_SETUP revision (owner_revision), not OWNER_RUN revision.
    manual.switch(run.base, run.clock, "owner", run.marker["run_id"], enabled=False)
    manual.switch(run.base, run.clock, "owner", run.marker["run_id"], enabled=True)
    resumed = current(isolated)
    assert resumed.marker["revision"] == run.marker["revision"]
    assert resumed.check()["revision"] > owner_rev
    with pytest.raises(Exception, match="PERMISSION_CHANGED"):
        manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())


def test_manual_job_rejects_early_hour_missing_sources_and_pause(isolated, monkeypatch):
    base, clock = isolated
    # Before 18:03 rejected.
    run = _prepare_run(isolated, monkeypatch, sim_hour=18, sim_minute=2, prepare_sources=False)
    _seed_send_row(base, run)
    with pytest.raises(Exception, match="WINDOW_CLOSED"):
        manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())

    # After 18:03 without INBOX / DISCOVERY_BOARD rejected.
    shared_run.move(run, minute(run.day, 18, 3))
    run = current(isolated)
    _seed_send_row(base, run)
    with pytest.raises(Exception, match="NOT_READY"):
        manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())

    # Paused run rejected.
    manual.switch(run.base, run.clock, "owner", run.marker["run_id"], enabled=False)
    with pytest.raises(Exception, match="PERMISSION_CHANGED"):
        manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())


def test_manual_job_send_callback_aborts_on_changed_send_row_and_keeps_reservation(
    isolated, monkeypatch
):
    base, clock = isolated
    run = _prepare_run(isolated, monkeypatch)
    send_row = _seed_send_row(base, run)
    _mock_secret(monkeypatch)
    http_called = []

    def tamper_before_http(route, headers, payload, factory, *, diagnose=False, timeout_s=None):
        http_called.append(route)
        return models.WireReply(200, {})

    orig_fetch = runtime._fetch_secret

    def fetch_then_tamper(provider):
        val = orig_fetch(provider)
        latest = base.get(*manual_job.SEND_KEY)
        base.commit(
            dict(
                latest, send_until=send_row["send_until"] - 1, expires_at=send_row["send_until"] - 1
            )
        )
        return val

    monkeypatch.setattr(runtime, "_fetch_secret", fetch_then_tamper)
    monkeypatch.setattr(models, "_send_http_direct", tamper_before_http)
    res = manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())
    assert res["state"] in ("DONE", "PARTIAL")
    assert not http_called
    # Reservation must remain held as UNKNOWN (no auto-release, no resend).
    store, _, _ = shared_run.session(run)
    due = str(run.day + timedelta(days=1))
    assert any(r["status"] == "UNKNOWN" for r in store.query("PROBE#" + due, "TRY#"))
    total = base.get("PROBE_DAY#" + str(clock.now().astimezone(JST).date()), "TOTAL")
    assert total["reserved_micro_usd"] > 0


def test_manual_job_send_callback_aborts_on_pause_resume_and_keeps_reservation(
    isolated, monkeypatch
):
    base, clock = isolated
    run = _prepare_run(isolated, monkeypatch)
    _seed_send_row(base, run)
    _mock_secret(monkeypatch)
    http_called = []

    def fail_if_http(route, headers, payload, factory, *, diagnose=False, timeout_s=None):
        http_called.append(route)
        return models.WireReply(200, {})

    orig_fetch = runtime._fetch_secret

    def fetch_then_pause_resume(provider):
        val = orig_fetch(provider)
        manual.switch(run.base, run.clock, "owner", run.marker["run_id"], enabled=False)
        manual.switch(run.base, run.clock, "owner", run.marker["run_id"], enabled=True)
        return val

    monkeypatch.setattr(runtime, "_fetch_secret", fetch_then_pause_resume)
    monkeypatch.setattr(models, "_send_http_direct", fail_if_http)
    res = manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())
    assert res["state"] in ("DONE", "PARTIAL")
    assert not http_called
    store, _, _ = shared_run.session(current(isolated))
    due = str(run.day + timedelta(days=1))
    assert any(r["status"] == "UNKNOWN" for r in store.query("PROBE#" + due, "TRY#"))
    total = base.get("PROBE_DAY#" + str(clock.now().astimezone(JST).date()), "TOTAL")
    assert total["reserved_micro_usd"] > 0


def test_manual_job_dns_timeout_bounds_direct_http_call():
    from threading import Event

    done = Event()

    def slow_connect(host, port, timeout, context):
        done.wait(0.5)
        raise TimeoutError()

    started = time.monotonic()
    reply = models._send_http_direct(
        ROUTES["select"],
        models.openai_headers("sk-test-0000000000000000000000"),
        b"{}",
        slow_connect,
        diagnose=True,
        timeout_s=0.05,
    )
    elapsed = time.monotonic() - started
    assert reply == models.WireReply(0, {}, "TIMEOUT")
    assert elapsed < 0.3
    done.set()


def test_manual_job_handler_sanitizes_errors_and_logs(isolated, monkeypatch, caplog):
    base, clock = isolated
    _setup_env(monkeypatch)
    monkeypatch.setattr(
        runtime, "client", lambda service: (_ for _ in ()).throw(RuntimeError(SECRET_VALUE))
    )
    with caplog.at_level(logging.ERROR, logger="pjt03.common.diagnostics"):
        res = manual_job.handler({"token": TOKEN}, FakeContext())
    assert res == {"state": "FAILED", "reason": "UNEXPECTED"}
    assert SECRET_VALUE not in json.dumps(res)
    assert SECRET_VALUE not in caplog.text
    # Normal delivery path unaffected when closing() runs cleanly.
    with closing(Mock()):
        pass


def test_manual_job_time_slice_resumes_and_checks_bulletins_and_stop(isolated, monkeypatch):
    base, clock = isolated
    clock.at = START
    _setup_env(monkeypatch)
    run = begin(isolated, monkeypatch, day=date(2027, 1, 20), bulletins=("workers",))
    shared_run.move(run, minute(run.day, 16))
    run = current(isolated)
    store, sim, permit = shared_run.session(run)
    due = run.day + timedelta(days=1)
    desk = Desk(store, sim, permit)
    sample = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_text())[0]
    batch = inputs(
        run,
        feeds={
            "https://rss.arxiv.org/rss/cs.IR": issue(
                ir(at=sim.now(), title=sample["title"], abstract=" ".join(sample["facts"])),
                at=sim.now(),
            )
        },
        send=None,
        send_until=None,
    )
    with shared_io.isolated(store, sim, batch):
        discovery.discover(
            desk, due, lambda: collect(store, sim.now(), purpose="early", grant=permit.grant)
        )
    shared_run.move(run, minute(run.day, 18, 3))
    run = current(isolated)
    _seed_send_row(base, run)
    # Active bulletin scope without a DONE BULLETINS marker -> NOT_READY.
    with pytest.raises(Hold, match="NOT_READY"):
        manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())
    # Verify TIME_SLICE NIGHT resumes cleanly once BULLETINS is DONE.
    store, sim, permit = shared_run.session(run)
    snap = f"BULLETINS#{due}"
    store.commit(
        dict(
            pk="BULLETINS",
            sk=due.isoformat(),
            state="DONE",
            grant=permit.grant,
            parts=1,
            snapshot=snap,
            checksum=shared_run.digest(shared_run.encoded([])),
        ),
        dict(
            pk="CACHE",
            sk=snap,
            rows=[],
            expires_at=int((sim.now() + timedelta(days=1)).timestamp()),
        ),
        dict(
            pk="NIGHT",
            sk=due.isoformat(),
            grant=permit.grant,
            state="WAITING",
            reason="TIME_SLICE",
            retry_at=0,
            until=0,
        ),
    )
    _mock_secret(monkeypatch)
    sent = []
    monkeypatch.setattr(
        models,
        "_send_http_direct",
        lambda route, headers, payload, factory, **kw: (
            sent.append(route) or _openai_reply(payload, route)
        ),
    )
    res = manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())
    assert res["state"] in ("DONE", "PARTIAL")
    assert sent


def test_manual_job_send_callback_does_not_recurse_inside_isolated(isolated, monkeypatch):
    base, clock = isolated
    run = _prepare_run(isolated, monkeypatch)
    store, sim, permit = shared_run.session(run)
    _seed_send_row(base, run)
    _mock_secret(monkeypatch)
    direct_called = []

    class FakeResp:
        status = 200
        length = 0

        def getheader(self, name):
            return None

        def read(self, limit):
            return b'{"status":"completed","output":[],"usage":{"input_tokens":1,"output_tokens":1,"input_tokens_details":{"cached_tokens":0},"output_tokens_details":{"reasoning_tokens":0}}}'

        def close(self):
            pass

    class FakeConn:
        def __init__(self, host, port, timeout, context):
            direct_called.append(host)

        def connect(self):
            pass

        def request(self, method, path, body, headers):
            assert headers["Authorization"] == f"Bearer {SECRET_VALUE}"

        def getresponse(self):
            return FakeResp()

        def close(self):
            pass

    send = manual_job._make_send(
        base, clock, run, base.get(*manual_job.SEND_KEY), FakeContext(), connection_factory=FakeConn
    )
    with shared_io.isolated(store, sim, inputs(run, send=send)):
        reply = send(ROUTES["select"], b'{"input":[]}')
    assert reply.status == 200
    assert direct_called == ["api.openai.com"]
