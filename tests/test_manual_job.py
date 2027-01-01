"""Offline tests for the dedicated manual OpenAI job Lambda entry point."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from datetime import date, datetime, timedelta
from io import BytesIO
from threading import Event, current_thread
from unittest.mock import Mock

import pytest
from manual_case import RUN, begin, current, inputs, pin
from test_daily_harvest import issue
from test_early_harvest import ir
from test_early_operations import isolated as isolated
from test_operations import env as env
from test_operations import mock_services
from test_six_articles import script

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


def _prepare_run(
    isolated,
    monkeypatch,
    *,
    day: date = date(2027, 1, 20),
    sim_hour=18,
    sim_minute=3,
    prepare_sources=True,
    bulletins=(),
    paper_count=1,
    setup=None,
):
    base, clock = isolated
    clock.at = START
    _setup_env(monkeypatch)
    run = begin(isolated, monkeypatch, day=day, bulletins=bulletins, setup=setup)
    if prepare_sources:
        shared_run.move(run, minute(run.day, 16))
        run = current(isolated)
        store, sim, permit = shared_run.session(run)
        due = run.day + timedelta(days=1)
        desk = Desk(store, sim, permit)
        sample = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_text())[0]
        entries = [
            ir(
                at=sim.now(),
                title=sample["title"] if i == 0 else f"Paper {i}: {sample['title']}",
                abstract=" ".join(sample["facts"]),
                paper=f"2701.{10000 + i}",
            )
            for i in range(paper_count)
        ]
        batch = inputs(
            run,
            feeds={"https://rss.arxiv.org/rss/cs.IR": issue(*entries, at=sim.now())},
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
    monkeypatch.setattr(
        runtime,
        "client",
        lambda service: sm if service == "secretsmanager" else orig_client(service),
    )
    return sm


def _script_six_transport(isolated, monkeypatch, run):
    """Reuse the six-format scripted replies from test_manual_send while keeping real transport."""
    store, sim, _ = shared_run.session(run)
    orig_send, orig_cred = models.send_once, runtime.credential
    calls = mock_services((store, sim), monkeypatch, lambda at, **kw: ir(at=at, **kw))
    monkeypatch.setattr("pjt03.daily.policy.NEW_ARTICLE_FORMAT", "six")
    script(monkeypatch, calls)
    scripted = models.send_once
    orig_http = models._send_http
    replies, sent = [], []

    def through_transport(route, prompt, data, *args, **kwargs):
        assert kwargs["api_key"] == "isolated-transport"
        replies.append(
            scripted(
                route, prompt, data, *args, **dict(kwargs, api_key="fixture-" + route.provider)
            )
        )
        return orig_send(route, prompt, data, *args, **kwargs)

    def fake_http(route, headers, payload, factory, *, diagnose=False, direct=False, end_mono=None):
        if not direct:
            return orig_http(route, headers, payload, factory, diagnose=diagnose)
        assert headers["Authorization"] == f"Bearer {SECRET_VALUE}"
        assert end_mono is not None and 0 < end_mono - time.monotonic() <= 130.0
        sent.append(route)
        return replies.pop()

    monkeypatch.setattr(models, "send_once", through_transport)
    monkeypatch.setattr(runtime, "credential", orig_cred)
    monkeypatch.setattr(models, "_send_http", fake_http)
    return calls, sent


def test_manual_job_success_and_duplicate_no_resend(isolated, monkeypatch):
    base, clock = isolated
    run = _prepare_run(isolated, monkeypatch)
    _seed_send_row(base, run)
    sm = _mock_secret(monkeypatch)
    calls, sent = _script_six_transport(isolated, monkeypatch, run)

    res = manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())
    assert set(res) == {"state", "reason"}
    assert res["state"] in ("DONE", "PARTIAL")
    assert [c for c in calls if c != "rss"] == ["select", "article", "check"]
    assert len(sent) == 3
    sm.get_secret_value.assert_called_once_with(SecretId=SECRET_ARN, VersionStage="AWSCURRENT")

    store, _, _ = shared_run.session(current(isolated))
    due = str(run.day + timedelta(days=1))
    attempts = list(store.query("PROBE#" + due, "TRY#"))
    total = store.get("PROBE_DAY#" + str(clock.now().astimezone(JST).date()), "TOTAL")
    assert total["reserved_micro_usd"] == 0
    spent = total["spent_micro_usd"]
    assert spent == sum(a["actual_micro_usd"] for a in attempts) > 0
    (row,) = store.query("NEWS", "")
    assert row["state"] == "READY"

    # Second call on the finished NIGHT must not resend or increase spend.
    res2 = manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())
    assert res2["state"] == res["state"]
    assert len(sent) == 3
    assert (
        store.get("PROBE_DAY#" + str(clock.now().astimezone(JST).date()), "TOTAL")[
            "spent_micro_usd"
        ]
        == spent
    )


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
    with pytest.raises(Hold, match="INVALID_ARGS"):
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
    monkeypatch.setattr(models, "_send_http", lambda *a, **k: pytest.fail("must not send"))

    _seed_send_row(base, run)
    with pytest.raises(Hold, match="PERMISSION_DENIED"):
        manual_job.execute(base, clock, {"token": "b" * 64}, FakeContext())

    owner_rev = run.check()["revision"]
    for change in (
        {"run_id": "f" * 32},
        {"marker_revision": 999},
        {"owner_revision": 999},
        {"owner_revision": None},
        {"manual_now": "2027-01-20T18:04:00+09:00"},
        {"expires_at": int((clock.now() + timedelta(hours=2)).timestamp())},
    ):
        _seed_send_row(base, run, **change)
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())

    soon = int((clock.now() + timedelta(seconds=190)).timestamp())
    _seed_send_row(base, run, send_until=soon)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())

    next_day = int((clock.now().replace(hour=0, minute=0) + timedelta(days=1, hours=1)).timestamp())
    _seed_send_row(base, run, send_until=next_day)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())

    _seed_send_row(base, run)
    res = manual_job.execute(base, clock, {"token": TOKEN}, FakeContext(190_000))
    assert res == {"state": "WAITING", "reason": "TIME_SLICE"}

    # Stop -> resume bumps OWNER_SETUP revision (owner_revision), not OWNER_RUN revision.
    manual.switch(run.base, run.clock, "owner", run.marker["run_id"], enabled=False)
    manual.switch(run.base, run.clock, "owner", run.marker["run_id"], enabled=True)
    resumed = current(isolated)
    assert resumed.marker["revision"] == run.marker["revision"]
    assert resumed.check()["revision"] > owner_rev
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())


def test_manual_job_rejects_early_hour_missing_sources_and_pause(isolated, monkeypatch):
    base, clock = isolated
    run = _prepare_run(isolated, monkeypatch, sim_hour=18, sim_minute=2, prepare_sources=False)
    _seed_send_row(base, run)
    with pytest.raises(Hold, match="WINDOW_CLOSED"):
        manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())

    shared_run.move(run, minute(run.day, 18, 3))
    run = current(isolated)
    _seed_send_row(base, run)
    with pytest.raises(Hold, match="NOT_READY"):
        manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())

    manual.switch(run.base, run.clock, "owner", run.marker["run_id"], enabled=False)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())


def test_manual_job_uses_manual_policy_day_for_bulletins_on_dec18(isolated, monkeypatch):
    base, clock = isolated
    run = _prepare_run(
        isolated,
        monkeypatch,
        day=date(2026, 12, 18),
        bulletins=("workers",),
    )
    _seed_send_row(base, run)
    sm = _mock_secret(monkeypatch)
    monkeypatch.setattr(models, "_send_http", lambda *a, **k: pytest.fail("must not send"))

    with pytest.raises(Hold, match="NOT_READY"):
        manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())
    sm.get_secret_value.assert_not_called()
    store, _, _ = shared_run.session(run)
    assert not store.get("NIGHT", str(run.day + timedelta(days=1)))


@pytest.mark.parametrize(
    "kind",
    [
        "record_grants",
        "fulltext_grants",
        "feed_rules",
        "record_versions",
        "pending_request",
        "document_right",
    ],
)
def test_manual_job_rejects_side_effecting_settings(isolated, monkeypatch, kind):
    base, clock = isolated
    setup_fn = None
    if kind in ("record_grants", "fulltext_grants", "feed_rules"):

        def setup_fn(row):
            if kind == "record_grants":
                row["record_grants"] = {"k": {"active": True}}
            elif kind == "fulltext_grants":
                row["fulltext_grants"] = {"e": {"key": "k"}}
            elif kind == "feed_rules":
                row["feed_rules"] = {"other": {"feed": "https://example.com/rss"}}

    run = _prepare_run(isolated, monkeypatch, setup=setup_fn)
    if kind in ("record_versions", "pending_request", "document_right"):
        store, _, _ = shared_run.session(run)
        due = str(run.day + timedelta(days=1))
        board = store.get(discovery.BOARD, due)
        if kind == "record_versions":
            board["record_versions"] = [{"id": "r1"}]
        elif kind == "pending_request":
            board["requests"] = [{"draft": True, "status": "PENDING", "rights": {}}]
        elif kind == "document_right":
            board["requests"] = [{"draft": False, "status": "DONE", "rights": {"document": "k"}}]
        store.commit(board)
    _seed_send_row(base, run)
    sm = _mock_secret(monkeypatch)
    monkeypatch.setattr(models, "_send_http", lambda *a, **k: pytest.fail("must not send"))

    with pytest.raises(Hold, match="PERMISSION_DENIED"):
        manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())
    sm.get_secret_value.assert_not_called()


def test_missing_key_stops_before_first_reservation(isolated, monkeypatch):
    base, clock = isolated
    run = _prepare_run(isolated, monkeypatch, paper_count=3)
    _seed_send_row(base, run)
    sm = _mock_secret(monkeypatch)
    sm.get_secret_value.side_effect = TimeoutError()
    result = manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())
    assert result == {"state": "WAITING", "reason": "MISSING_KEY"}
    sm.get_secret_value.assert_called_once()
    store, _, _ = shared_run.session(run)
    assert not list(store.query("PROBE#" + str(run.day + timedelta(days=1)), "TRY#"))
    assert not base.get("PROBE_DAY#" + str(clock.now().astimezone(JST).date()), "TOTAL")


@pytest.mark.parametrize("tamper", ["send_row", "pause_resume"])
def test_manual_job_stops_without_unknown_chain(isolated, monkeypatch, tamper):
    base, clock = isolated
    run = _prepare_run(isolated, monkeypatch, paper_count=3)
    send_row = _seed_send_row(base, run)
    sm = _mock_secret(monkeypatch)
    original = manual_job._transport

    def break_at_send(*args, **kwargs):
        verify, send = original(*args, **kwargs)

        def interrupted(route, payload):
            change_permission()
            return send(route, payload)

        return verify, interrupted

    def change_permission():
        if tamper == "send_row":
            latest = base.get(*manual_job.SEND_KEY)
            base.commit(
                dict(
                    latest,
                    send_until=send_row["send_until"] - 1,
                    expires_at=send_row["send_until"] - 1,
                )
            )
        else:
            manual.switch(run.base, run.clock, "owner", run.marker["run_id"], enabled=False)
            manual.switch(run.base, run.clock, "owner", run.marker["run_id"], enabled=True)

    monkeypatch.setattr(manual_job, "_transport", break_at_send)
    monkeypatch.setattr(models, "HTTPSConnection", lambda *a, **k: pytest.fail("unexpected POST"))
    res = manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())
    assert res == {"state": "WAITING", "reason": "PERMISSION_CHANGED"}
    sm.get_secret_value.assert_called_once()
    store, _, _ = shared_run.session(current(isolated))
    due = str(run.day + timedelta(days=1))
    attempts = list(store.query("PROBE#" + due, "TRY#"))
    assert [a["status"] for a in attempts] == ["UNKNOWN"]
    assert (
        base.get("PROBE_DAY#" + str(clock.now().astimezone(JST).date()), "TOTAL")[
            "reserved_micro_usd"
        ]
        > 0
    )


def test_manual_job_verifier_stops_before_reserve_on_low_lambda_time(isolated, monkeypatch):
    base, clock = isolated
    run = _prepare_run(isolated, monkeypatch, paper_count=2)
    _seed_send_row(base, run)
    sm = _mock_secret(monkeypatch)
    ctx = FakeContext(190_000)
    res = manual_job.execute(base, clock, {"token": TOKEN}, ctx)
    assert res == {"state": "WAITING", "reason": "TIME_SLICE"}
    sm.get_secret_value.assert_not_called()
    store, _, _ = shared_run.session(current(isolated))
    due = str(run.day + timedelta(days=1))
    assert not list(store.query("PROBE#" + due, "TRY#"))


def test_manual_job_dns_timeout_never_sends_post_in_background():
    release = Event()
    posted = []

    class SlowConn:
        def __init__(self, host, port, timeout, context):
            pass

        def connect(self):
            release.wait(0.5)

        def request(self, *args, **kwargs):
            posted.append(1)

        def close(self):
            pass

    started = time.monotonic()
    reply = models._send_http(
        ROUTES["select"],
        models._headers({"Authorization": "Bearer sk-test-0000000000000000000000"}),
        b"{}",
        SlowConn,
        diagnose=True,
        direct=True,
        end_mono=started + 0.05,
    )
    elapsed = time.monotonic() - started
    assert reply == models.WireReply(0, {}, "TIMEOUT")
    assert elapsed < 0.3
    release.set()
    time.sleep(0.05)
    assert not posted


def test_manual_job_handler_sanitizes_errors_and_logs(isolated, monkeypatch, caplog):
    _setup_env(monkeypatch)
    monkeypatch.setattr(
        runtime, "client", lambda service: (_ for _ in ()).throw(RuntimeError(SECRET_VALUE))
    )
    with caplog.at_level(logging.ERROR, logger="pjt03.common.diagnostics"):
        res = manual_job.handler({"token": TOKEN}, FakeContext())
    assert res == {"state": "FAILED", "reason": "UNEXPECTED"}
    assert SECRET_VALUE not in json.dumps(res)
    assert SECRET_VALUE not in caplog.text


def test_manual_job_time_slice_resumes_and_checks_bulletins(isolated, monkeypatch):
    base, clock = isolated
    run = _prepare_run(isolated, monkeypatch, bulletins=("workers",))
    _seed_send_row(base, run)
    with pytest.raises(Hold, match="NOT_READY"):
        manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())

    store, sim, permit = shared_run.session(run)
    due = run.day + timedelta(days=1)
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
    calls, sent = _script_six_transport(isolated, monkeypatch, run)
    res = manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())
    assert res["state"] in ("DONE", "PARTIAL")
    assert [c for c in calls if c != "rss"] == ["select", "article", "check"]
    assert len(sent) == 3


def test_manual_job_send_callback_posts_on_caller_thread_without_recursion(isolated, monkeypatch):
    base, clock = isolated
    run = _prepare_run(isolated, monkeypatch)
    store, sim, _ = shared_run.session(run)
    _seed_send_row(base, run)
    _mock_secret(monkeypatch)
    caller = current_thread()
    events = []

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
            events.append(("connect", host))

        def connect(self):
            pass

        def request(self, method, path, body, headers):
            assert current_thread() is caller
            assert headers["Authorization"] == f"Bearer {SECRET_VALUE}"
            events.append(("request", path))

        def getresponse(self):
            return FakeResp()

        def close(self):
            pass

    verify, send = manual_job._transport(
        base, clock, run, base.get(*manual_job.SEND_KEY), FakeContext(), connection_factory=FakeConn
    )
    with shared_io.isolated(store, sim, inputs(run, send=send)):
        verify()
        reply = send(ROUTES["select"], b'{"input":[]}')
    assert reply.status == 200
    assert events == [("connect", "api.openai.com"), ("request", "/v1/responses")]


def _invoke_editor(run, environment):
    """Call the operator's script with a mocked Lambda. An absent environment is None."""
    from scripts import manual_editor

    fn = dict(
        CodeSha256="sha",
        Handler="bootstrap.editor",
        State="Active",
        LastUpdateStatus="Successful",
        **{} if environment is None else dict(Environment=environment),
    )
    client = Mock()
    client.get_function_configuration.return_value = fn
    client.invoke.return_value = dict(StatusCode=200, Payload=BytesIO(b'{"state": "DONE"}'))
    until = run.clock.now() + timedelta(hours=1)

    def act():
        aws = Mock(client=Mock(return_value=client))
        return manual_editor.invoke(aws, run, send_until=until, code_sha256="sha")

    return client, act


@pytest.mark.parametrize("pinned", [False, True])
def test_manual_editor_sends_when_the_function_has_the_same_ledger(isolated, monkeypatch, pinned):
    isolated[1].at = START
    run = begin(isolated, monkeypatch)
    if pinned:
        run = pin(isolated, monkeypatch, run)
    ledger = dict(EDITORIAL_LEDGER_ID=RUN) if pinned else {}
    client, act = _invoke_editor(run, dict(Variables=dict(PURPOSE="early", **ledger)))
    assert act() == {"state": "DONE"}
    client.invoke.assert_called_once()
    row = isolated[0].get("MANUAL#SETUP", "SEND")
    token = json.loads(client.invoke.call_args.kwargs["Payload"])["token"]
    assert row["token_hash"] == hashlib.sha256(token.encode()).hexdigest()


@pytest.mark.parametrize(
    "pinned, environment",
    [
        (False, None),
        (False, {}),
        (False, dict(Error=dict(ErrorCode="AccessDeniedException"), Variables={})),
        (False, dict(Variables=dict(EDITORIAL_LEDGER_ID=RUN))),
        (False, dict(Variables=dict(EDITORIAL_LEDGER_ID=""))),
        (True, None),
        (True, dict(Error=dict(ErrorCode="x"), Variables=dict(EDITORIAL_LEDGER_ID=RUN))),
        (True, dict(Variables={})),
        (True, dict(Variables=dict(EDITORIAL_LEDGER_ID="c" * 32))),
    ],
)
def test_manual_editor_stops_before_the_send_row(isolated, monkeypatch, pinned, environment):
    """A function that may use another ledger gets no permission and is never called."""
    base, clock = isolated
    clock.at = START
    run = begin(isolated, monkeypatch)
    if pinned:
        run = pin(isolated, monkeypatch, run)
    _seed_send_row(base, run)
    before = base.get("MANUAL#SETUP", "SEND")
    client, act = _invoke_editor(run, environment)
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        act()
    client.invoke.assert_not_called()
    assert base.get("MANUAL#SETUP", "SEND") == before
