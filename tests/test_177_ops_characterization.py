"""Characterization and regression tests pinning pre-#177 startup, watch, and analytics behavior.

Covers normal, error, and boundary behaviors across:
1. Scheduler entrypoints, clock/slot windows, lanes, and morning lease fencing
   (``worker.py``, ``morning.py``, ``daily/jobs.py``)
2. Morning delivery verification, remote probe, and independent watch without log leakage
   (``daily/web_check.py``, ``operations/watch.py``, ``operations/probe.py``)
3. Operational insights, publication integrity categories, visibility, overtaken detection,
   and interest summaries (``operations/insights.py``, ``operations/interests.py``)

Runs entirely on in-memory moto/fake stores (no DynamoDB Local on port 8000).
"""

import json
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from test_daily_cycle import MORNING
from test_early_operations import isolated as isolated
from test_operations import env as env
from test_operations import mock_services, start

from pjt03.adapters.dynamo import pack, unpack
from pjt03.common.clock import JST, FixtureClock, millis, slot_id, utc
from pjt03.common.config import OperationsLedger
from pjt03.daily import early, jobs, web_check
from pjt03.daily.approval import article_seal, bind_draft, question_approval
from pjt03.daily.desk import Desk, minute
from pjt03.daily.harvest import DAILY_START
from pjt03.daily.publication import _snapshot_digest, _version_token
from pjt03.operations import insights, interests, morning, probe, runtime, watch, worker
from pjt03.reader.contract import ApiError
from pjt03.reader.daily import DailyShelf
from pjt03.reader.daily import entry_version as public_version
from pjt03.reader.service import Reader, Role

WATCH_CTX = SimpleNamespace(
    invoked_function_arn=(
        "arn:aws:lambda:us-east-1:000000000000:function:pjt03-course-operations-watch"
    )
)


def _snap_issue(
    day: str,
    *,
    grant: str,
    ids: list[str],
    seals: list[str],
    approved_pairs: list[tuple[str, str]],
    expected_pairs: list[tuple[str, str]],
    limit: int | None = 3,
    version: int = 1,
    at: int | None = None,
    tamper_digest: bool = False,
) -> dict:
    d = date.fromisoformat(day)
    cutoff = millis(minute(d, 6, 45))
    issued_at = millis(minute(d, 7)) if at is None else at
    approved = sorted(_version_token(grant, day, k, s) for k, s in approved_pairs)
    expected = [_version_token(grant, day, k, s) for k, s in expected_pairs]
    snap = dict(
        version=version,
        approved_at_cutoff=len(approved),
        publishable_at_release=len(approved),
        publication_limit=limit,
        expected=expected,
        approved=approved,
    )
    snap["digest"] = "0" * 64 if tamper_digest else _snapshot_digest(grant, day, cutoff, snap)
    return dict(
        pk="ISSUE",
        sk=day,
        grant=grant,
        at=issued_at,
        cutoff=cutoff,
        ids=ids,
        seals=seals,
        pending=0,
        partial=False,
        publication_snapshot=snap,
    )


# ---------------------------------------------------------------------------
# 1. Scheduler entrypoints, slot windows, lanes, and morning lease fencing
# ---------------------------------------------------------------------------


def test_worker_invoke_early_and_check_only_disabled_without_db_access(monkeypatch):
    def fail_client(service):
        pytest.fail(f"unexpected AWS client call: {service}")

    monkeypatch.setattr(worker, "client", fail_client)

    # PURPOSE=early is permanently closed in _invoke: returns DISABLED with zero DB access.
    monkeypatch.setenv("PURPOSE", "early")
    monkeypatch.delenv("CHECK_ONLY", raising=False)
    assert worker.job({"scheduled_at": "2027-01-02T16:00:00+09:00"}, None) == {"state": "DISABLED"}
    assert worker.morning({"scheduled_at": "2027-01-02T07:00:00+09:00"}, None) == {
        "state": "DISABLED"
    }

    # CHECK_ONLY=true also short-circuits with DISABLED and zero DB access even on daily.
    monkeypatch.setenv("PURPOSE", "daily")
    monkeypatch.setenv("CHECK_ONLY", "true")
    assert worker.job({"scheduled_at": "2027-02-07T18:00:00+09:00"}, None) == {"state": "DISABLED"}
    assert worker.morning({"scheduled_at": "2027-02-08T07:00:00+09:00"}, None) == {
        "state": "DISABLED"
    }

    # Unexpected error inside _invoke is masked as RuntimeError("OPERATIONS_JOB_FAILED").
    monkeypatch.delenv("CHECK_ONLY")

    def boom(service):
        raise ConnectionError("secret-endpoint-10.0.0.1")

    monkeypatch.setattr(worker, "client", boom)
    with pytest.raises(RuntimeError, match="^OPERATIONS_JOB_FAILED$"):
        worker.job({}, None)


def test_worker_execute_slot_validation_lane_separation_and_lifecycle(env, monkeypatch):
    store, clock = env
    # Before setup -> NOT_CONFIGURED.
    assert worker.execute(store, clock, {}) == {"state": "NOT_CONFIGURED"}

    start(env)
    # Paused or LIVE_ENABLED=false -> DISABLED.
    monkeypatch.setenv("LIVE_ENABLED", "false")
    assert worker.execute(store, clock, {}) == {"state": "DISABLED"}
    monkeypatch.setenv("LIVE_ENABLED", "true")

    # Slot validation on daily:
    # 07:00, 07:05, 07:10, and 15-min marks are valid; 08:05, :01, seconds!=0, naive, >3m delay fail.
    bad_slots = [
        (datetime(2027, 2, 8, 8, 5, tzinfo=JST), datetime(2027, 2, 8, 8, 5, tzinfo=JST)),
        (datetime(2027, 2, 8, 18, 1, tzinfo=JST), datetime(2027, 2, 8, 18, 1, tzinfo=JST)),
        (datetime(2027, 2, 8, 18, 0, 1, tzinfo=JST), datetime(2027, 2, 8, 18, 0, 1, tzinfo=JST)),
        (datetime(2027, 2, 8, 18, 0), datetime(2027, 2, 8, 18, 0, tzinfo=JST)),
        (datetime(2027, 2, 8, 18, 0, tzinfo=JST), datetime(2027, 2, 8, 17, 59, 59, tzinfo=JST)),
        (datetime(2027, 2, 8, 18, 0, tzinfo=JST), datetime(2027, 2, 8, 18, 3, 0, tzinfo=JST)),
    ]
    for scheduled_at, now_at in bad_slots:
        clock.at = now_at
        with pytest.raises(ValueError):
            worker.execute(store, clock, {"scheduled_at": scheduled_at.isoformat()}, lane="job")

    # Extra or missing keys in event -> ValueError.
    clock.at = datetime(2027, 2, 8, 18, 0, tzinfo=JST)
    with pytest.raises(ValueError):
        worker.execute(store, clock, {"scheduled_at": clock.at.isoformat(), "extra": 1}, lane="job")

    # Wrong lane: job during 07:05 (morning window) -> REJECTED without consuming SCHEDULED/<slot>.
    slot_0705 = datetime(2027, 2, 8, 7, 5, tzinfo=JST)
    clock.at = slot_0705 + timedelta(minutes=2, seconds=59)  # exact upper lag boundary (< 3 min)
    assert worker.execute(store, clock, {"scheduled_at": slot_0705.isoformat()}, lane="job") == {
        "state": "REJECTED"
    }
    # Idempotent repeat of wrong lane.
    assert worker.execute(store, clock, {"scheduled_at": slot_0705.isoformat()}, lane="job") == {
        "state": "REJECTED"
    }
    assert store.get("SCHEDULED", "REJECT#job#" + slot_id(slot_0705))["state"] == "REJECTED"
    assert not store.get("SCHEDULED", slot_id(slot_0705))

    # Real morning lane on 07:05 succeeds on the untouched slot; repeating returns DUPLICATE.
    monkeypatch.setattr(worker, "publish", lambda *a: {"state": "NO_PUBLICATION"})
    assert worker.execute(
        store, clock, {"scheduled_at": slot_0705.isoformat()}, lane="morning"
    ) == {"state": "NO_PUBLICATION"}
    assert worker.execute(
        store, clock, {"scheduled_at": slot_0705.isoformat()}, lane="morning"
    ) == {"state": "DUPLICATE"}

    # Wrong lane: morning during 18:00 (job window) -> REJECTED.
    slot_1800 = datetime(2027, 2, 8, 18, 0, tzinfo=JST)
    clock.at = slot_1800
    assert worker.execute(
        store, clock, {"scheduled_at": slot_1800.isoformat()}, lane="morning"
    ) == {"state": "REJECTED"}

    # Expired binding: morning lane returns EXPIRED without setting revoked; job lane sets revoked.
    clock.at = datetime(2027, 2, 26, 7, 0, tzinfo=JST)
    assert worker.execute(store, clock, {"scheduled_at": clock.at.isoformat()}, lane="morning") == {
        "state": "EXPIRED"
    }
    assert "revoked" not in store.get("SETUP", "READY")
    res = worker.execute(store, clock, {"scheduled_at": clock.at.isoformat()}, lane="job")
    assert res["state"] == "EXPIRED" and "removed" in res
    assert store.get("SETUP", "READY")["revoked"] is True


def test_early_scheduled_slot_rules_and_morning_lane_rejection(isolated):
    store, clock = isolated
    # lane="morning" is forbidden on early ledger.
    with pytest.raises(ValueError):
        worker.execute(store, clock, {"scheduled_at": clock.at.isoformat()}, lane="morning")

    # early.scheduled boundaries: 16:00..17:45 on :00/:15/:30/:45; >=18:03 or <07:00 on :03/:18/:33/:48;
    # 07:00/05/10/15 valid; 18:00 rejected.
    for valid_at in (
        datetime(2026, 12, 16, 16, 0, tzinfo=JST),
        datetime(2026, 12, 16, 17, 45, tzinfo=JST),
        datetime(2026, 12, 16, 18, 3, tzinfo=JST),
        datetime(2026, 12, 17, 6, 48, tzinfo=JST),
        datetime(2026, 12, 17, 7, 0, tzinfo=JST),
        datetime(2026, 12, 17, 7, 5, tzinfo=JST),
        datetime(2026, 12, 17, 7, 10, tzinfo=JST),
        datetime(2026, 12, 17, 7, 15, tzinfo=JST),
    ):
        assert early.scheduled(valid_at) is True
    for invalid_at in (
        datetime(2026, 12, 16, 18, 0, tzinfo=JST),
        datetime(2026, 12, 16, 16, 3, tzinfo=JST),
        datetime(2026, 12, 17, 7, 3, tzinfo=JST),
        datetime(2026, 12, 17, 7, 20, tzinfo=JST),
    ):
        assert early.scheduled(invalid_at) is False

    clock.at = datetime(2026, 12, 16, 18, 0, tzinfo=JST)
    with pytest.raises(ValueError):
        worker.execute(store, clock, {"scheduled_at": clock.at.isoformat()})


def test_morning_run_lease_fencing_time_slice_and_probe_guard(env, monkeypatch):
    store, clock = env
    start(env)
    clock.at = MORNING  # 07:00 JST
    permit = runtime.active(store, clock.now())
    day_key = "RUN#MORNING#" + MORNING.date().isoformat()

    # 1) Active unexpired lease from another invocation -> LEASE_BUSY on 07:00/07:05 slot.
    store.commit(
        dict(
            pk="SCHEDULED",
            sk=day_key,
            owner="other-owner",
            lease_until=millis(clock.at) + 60_000,
            state="RUNNING",
            started=millis(clock.at),
        )
    )
    assert morning.publish(store, clock, permit, clock.at, clock.monotonic(), None) == {
        "state": "LEASE_BUSY"
    }

    # 2) Once lease expires, publish acquires, runs tick, and releases lease cleanly.
    clock.at = MORNING + timedelta(minutes=5)
    monkeypatch.setattr(morning, "tick", lambda *a, **kw: {"state": "NO_PUBLICATION"})
    assert morning.publish(store, clock, permit, clock.at, clock.monotonic(), None) == {
        "state": "NO_PUBLICATION"
    }
    released = store.get("SCHEDULED", day_key)
    assert released["state"] == "NO_PUBLICATION" and released["lease_until"] == 0
    assert "owner" not in released

    # 3) TIME_SLICE triggers on: cutoff (07:15), WORK_S (90s), or Lambda remaining time <= 30s.
    # Acquire at 07:12:30 so lease_until (07:15:30) stays valid while approaching the 07:15 cutoff.
    clock.at = MORNING.replace(minute=12, second=30)
    run = morning.MorningRun(store, clock, clock.at, clock.monotonic(), None)
    run.acquire(permit.grant)

    # Approaching 07:15 within reserve_ms (4s) -> TIME_SLICE.
    clock.at = MORNING.replace(minute=14, second=56)
    with pytest.raises(morning.Interrupted, match="TIME_SLICE"):
        run.before_probe()

    # Remaining Lambda time <= RESERVE_MS + reserve_ms -> TIME_SLICE.
    clock.at = MORNING.replace(minute=13, second=0)
    ctx_low = SimpleNamespace(get_remaining_time_in_millis=lambda: morning.RESERVE_MS + 4_000)
    run_low = morning.MorningRun(
        store, clock, MORNING.replace(minute=12, second=30), clock.monotonic(), ctx_low
    )
    run_low.row = run.row
    with pytest.raises(morning.Interrupted, match="TIME_SLICE"):
        run_low.before_probe()

    # Elapsed monotonic >= WORK_S -> TIME_SLICE.
    run_slow = morning.MorningRun(
        store,
        clock,
        MORNING.replace(minute=12, second=30),
        clock.monotonic() - morning.WORK_S,
        None,
    )
    run_slow.row = run.row
    with pytest.raises(morning.Interrupted, match="TIME_SLICE"):
        run_slow._check()

    # Concurrent owner takeover detected by before_probe() -> LEASE_LOST.
    cur = store.get("SCHEDULED", day_key)
    store.commit(dict(cur, owner="hijacked"))
    with pytest.raises(morning.Interrupted, match="LEASE_LOST"):
        run.before_probe()


# ---------------------------------------------------------------------------
# 2. Morning delivery verification, remote probe, monitor, and watch
# ---------------------------------------------------------------------------


def test_web_check_confirmed_at_verify_remote_and_retry_boundaries(env, monkeypatch):
    store, clock = env
    mock_services(env, monkeypatch)
    start(env)
    clock.at = MORNING
    day = MORNING.date().isoformat()
    permit = runtime.active(store, clock.now())
    desk = Desk(store, clock, permit)

    issue_row = dict(
        pk="ISSUE",
        sk=day,
        grant=permit.grant,
        at=millis(MORNING),
        ids=[],
        seals=[],
        partial=False,
        pending=0,
    )
    store.commit(issue_row)

    # confirmed_at exact boundaries: [issue.at, 07:15:00] inclusive, 07:15:00.001 rejected.
    ident = web_check._identity(issue_row)
    deadline_ms = millis(minute(MORNING.date(), 7, 15))
    assert (
        web_check.confirmed_at(issue_row, dict(state="OK", issue=ident, at=deadline_ms))
        == deadline_ms
    )
    assert (
        web_check.confirmed_at(issue_row, dict(state="OK", issue=ident, at=deadline_ms + 1)) is None
    )
    assert (
        web_check.confirmed_at(issue_row, dict(state="OK", issue=ident, at=millis(MORNING) - 1))
        is None
    )
    assert (
        web_check.confirmed_at(issue_row, dict(state="OK", issue="wrong", at=deadline_ms)) is None
    )
    assert (
        web_check.confirmed_at(issue_row, dict(state="CHECK_REQUIRED", issue=ident, at=deadline_ms))
        is None
    )

    # verify_remote classifications: INDEX_MISMATCH, SEARCH_MISMATCH, WEB_UNREACHABLE, Interrupted.
    expected_news = Reader(DailyShelf(desk), clock, lambda: Role.MONITOR).news()
    monkeypatch.setattr(probe, "get", lambda **kw: dict(items=[{"entry_id": "bad"}], status="x"))
    assert probe.verify_remote(desk, issue_row) == "INDEX_MISMATCH"

    calls = 0

    def bad_search(**kw):
        nonlocal calls
        calls += 1
        return expected_news if not kw else dict(items=[{"entry_id": "extra"}], status="x")

    monkeypatch.setattr(probe, "get", bad_search)
    assert probe.verify_remote(desk, issue_row) == "SEARCH_MISMATCH"

    monkeypatch.setattr(probe, "get", lambda **kw: (_ for _ in ()).throw(OSError("timeout")))
    assert probe.verify_remote(desk, issue_row) == "WEB_UNREACHABLE"

    # Interrupted from MorningRun must NOT be swallowed into WEB_UNREACHABLE.
    monkeypatch.setattr(
        probe, "get", lambda **kw: (_ for _ in ()).throw(morning.Interrupted("TIME_SLICE"))
    )
    with pytest.raises(morning.Interrupted, match="TIME_SLICE"):
        probe.verify_remote(desk, issue_row)

    # check_delivery retry flow: 1st fails -> CHECK_REQUIRED (attempts=1), 2nd succeeds -> OK
    # (attempts=2, preserves last_failure), 3rd returns cached OK without re-probing.
    probe_calls = []

    def flaky_probe(**kw):
        probe_calls.append(kw)
        if len(probe_calls) == 1:
            raise OSError("transient")
        return expected_news

    monkeypatch.setattr(probe, "get", flaky_probe)
    r1 = web_check.check_delivery(desk, issue_row)
    assert (r1["state"], r1["reason"], r1["attempts"], r1["last_failure"]) == (
        "CHECK_REQUIRED",
        "WEB_UNREACHABLE",
        1,
        "WEB_UNREACHABLE",
    )
    r2 = web_check.check_delivery(desk, issue_row)
    assert (r2["state"], r2["reason"], r2["attempts"], r2["last_failure"]) == (
        "OK",
        "",
        2,
        "WEB_UNREACHABLE",
    )
    count_after_ok = len(probe_calls)
    r3 = web_check.check_delivery(desk, issue_row)
    assert r3["state"] == "OK" and len(probe_calls) == count_after_ok

    # Verification finishing after 07:15:00 on unconfirmed day records WEB_LATE.
    day2 = (MORNING + timedelta(days=1)).date().isoformat()
    issue2 = {k: v for k, v in issue_row.items() if k != "revision"}
    issue2.update(sk=day2, at=millis(MORNING + timedelta(days=1)))
    store.commit(issue2)
    clock.at = minute(date.fromisoformat(day2), 7, 15) + timedelta(milliseconds=1)
    expected_news2 = Reader(DailyShelf(desk), clock, lambda: Role.MONITOR).news()
    monkeypatch.setattr(probe, "get", lambda **kw: expected_news2)
    late = web_check.check_delivery(desk, issue2)
    assert (late["state"], late["reason"]) == ("CHECK_REQUIRED", "WEB_LATE")


def test_jobs_monitor_recording_conditions(env, monkeypatch):
    store, clock = env
    start(env)
    permit = runtime.active(store, clock.now())
    desk = Desk(store, clock, permit)

    # 1) Missing ISSUE at 07:15 -> MISSING_ISSUE.
    d1 = MORNING.date()
    clock.at = minute(d1, 7, 15)
    m1 = jobs._monitor(desk)
    assert (m1["state"], m1["reason"]) == ("CHECK_REQUIRED", "MISSING_ISSUE")
    # Idempotent: calling _monitor again returns persisted row even if clock moves.
    clock.at = minute(d1, 7, 16)
    assert jobs._monitor(desk)["reason"] == "MISSING_ISSUE"

    # 2) Not at 07:15 (e.g. 07:16) -> MONITOR_LATE.
    d2 = d1 + timedelta(days=1)
    clock.at = minute(d2, 7, 16)
    m2 = jobs._monitor(desk)
    assert (m2["state"], m2["reason"]) == ("CHECK_REQUIRED", "MONITOR_LATE")

    # 3) Unconfirmed WEB_CHECK -> propagates WEB_CHECK reason (or WEB_UNCONFIRMED if absent).
    d3 = d1 + timedelta(days=2)
    issue3 = dict(
        pk="ISSUE",
        sk=d3.isoformat(),
        grant=permit.grant,
        at=millis(minute(d3, 7)),
        ids=[],
        seals=[],
        partial=False,
        pending=0,
    )
    store.commit(
        issue3,
        dict(
            pk="WEB_CHECK",
            sk=d3.isoformat(),
            issue=web_check._identity(issue3),
            state="CHECK_REQUIRED",
            reason="WEB_UNREACHABLE",
            at=millis(minute(d3, 7, 5)),
        ),
    )
    clock.at = minute(d3, 7, 15)
    m3 = jobs._monitor(desk)
    assert (m3["state"], m3["reason"]) == ("CHECK_REQUIRED", "WEB_UNREACHABLE")

    # 4) Confirmed WEB_CHECK + OK verify -> OK; partial issue -> PARTIAL.
    d4 = d1 + timedelta(days=3)
    issue4 = {k: v for k, v in issue3.items() if k != "revision"}
    issue4.update(sk=d4.isoformat(), at=millis(minute(d4, 7)), partial=True)
    store.commit(
        issue4,
        dict(
            pk="WEB_CHECK",
            sk=d4.isoformat(),
            issue=web_check._identity(issue4),
            state="OK",
            reason="",
            at=millis(minute(d4, 7, 2)),
        ),
    )
    clock.at = minute(d4, 7, 15)
    monkeypatch.setattr(jobs, "verify", lambda d, i: "")
    m4 = jobs._monitor(desk)
    assert (m4["state"], m4["reason"]) == ("CHECK_REQUIRED", "PARTIAL")


def test_watch_independent_checks_early_noop_and_log_privacy(monkeypatch, capsys):
    # 1) PURPOSE=early -> OUTSIDE_WINDOW without DB client call and without raising.
    monkeypatch.setenv("ACCOUNT_ID", "000000000000")
    monkeypatch.setenv("TABLE", OperationsLedger.table)
    monkeypatch.setenv("PURPOSE", "early")
    monkeypatch.setenv("UNTIL", "2027-02-26T00:00:00+09:00")
    monkeypatch.setattr(watch, "client", lambda svc: pytest.fail("no DB access in early watch"))
    out = watch.handler({"scheduled_at": "2027-02-07T18:15:00+09:00"}, WATCH_CTX)
    assert out["reason"] == "OUTSIDE_WINDOW"
    capsys.readouterr()

    # 2) Daily watch checks: START, DELIVERY, MONITOR phases + safe log redaction on failure.
    monkeypatch.setenv("PURPOSE", "daily")
    start_at = DAILY_START.replace(hour=18)
    end_at = DAILY_START + timedelta(days=16)
    day_0715 = (start_at + timedelta(days=1)).replace(hour=7, minute=15)
    key = day_0715.date().isoformat()
    clock = FixtureClock(start_at)
    monkeypatch.setattr(watch, "Clock", lambda: clock)

    tables = {
        "SETUP": dict(grant="g-secret-token", purpose="daily", until=millis(end_at)),
        "SCHEDULED": dict(started=millis(start_at), state="WAITING"),
        "NIGHT": dict(grant="g-secret-token", state="RUNNING"),
        "ISSUE": dict(
            grant="g-secret-token",
            at=millis(day_0715 - timedelta(minutes=15)),
            sk=key,
            partial=False,
            ids=[],
            seals=[],
        ),
        "MONITOR": dict(state="OK", published=0, at=millis(day_0715)),
    }
    tables["WEB_CHECK"] = dict(
        issue=web_check._identity(tables["ISSUE"]), at=millis(day_0715), state="OK"
    )

    def fake_get_item(**args):
        pk = unpack(args["Key"])["pk"].removeprefix("DAILY#")
        attrs = args["ExpressionAttributeNames"]
        if pk not in tables:
            return {}
        return {"Item": pack({k: v for k, v in tables[pk].items() if k in attrs.values()})}

    monkeypatch.setattr(
        watch, "client", lambda svc: SimpleNamespace(get_item=fake_get_item, close=lambda: None)
    )

    def run_watch(target, *, delay=5, ctx=WATCH_CTX, extra=None):
        clock.at = utc(target + timedelta(seconds=delay))
        event = dict(scheduled_at=utc(target).isoformat(), **(extra or {}))
        return watch.handler(event, ctx)

    # START phase (18:15): SCHEDULED=WAITING + NIGHT=RUNNING is OK (retry reacquired batch).
    res_start = run_watch(start_at + timedelta(minutes=15))
    assert (res_start["phase"], res_start["reason"]) == ("START", "OK")

    # START phase with late start (>=3 min lag) -> LATE_START raises DELIVERY_WATCH_FAILURE.
    tables["SCHEDULED"]["started"] = millis(start_at + timedelta(minutes=3))
    with pytest.raises(RuntimeError, match="DELIVERY_WATCH_FAILURE"):
        run_watch(start_at + timedelta(minutes=15))
    logged = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert logged["reason"] == "LATE_START"
    assert "g-secret-token" not in json.dumps(logged)

    # MONITOR phase (07:18): MONITOR.at at 07:16 (outside [07:15, 07:16)) -> MONITOR_UNCONFIRMED.
    tables["MONITOR"]["at"] = millis(day_0715 + timedelta(minutes=1))
    with pytest.raises(RuntimeError, match="DELIVERY_WATCH_FAILURE"):
        run_watch(day_0715.replace(minute=18))
    logged_mon = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert (logged_mon["phase"], logged_mon["reason"]) == ("MONITOR", "MONITOR_UNCONFIRMED")

    # MONITOR phase (07:18): published count mismatch -> MONITOR_UNCONFIRMED.
    tables["MONITOR"]["at"] = millis(day_0715)
    tables["MONITOR"]["published"] = 1
    with pytest.raises(RuntimeError, match="DELIVERY_WATCH_FAILURE"):
        run_watch(day_0715.replace(minute=18))
    assert json.loads(capsys.readouterr().out.strip())["reason"] == "MONITOR_UNCONFIRMED"

    # Bad ARN or secret in event -> reason=UNVERIFIED, zero secret leakage in stdout log.
    bad_ctx = SimpleNamespace(invoked_function_arn="arn:aws:lambda:us-east-1:999999999999:wrong")
    with pytest.raises(RuntimeError, match="DELIVERY_WATCH_FAILURE"):
        run_watch(day_0715, ctx=bad_ctx, extra={"secret": "TOP_SECRET_VALUE"})
    raw_log = capsys.readouterr().out
    assert json.loads(raw_log)["reason"] == "UNVERIFIED"
    assert "TOP_SECRET_VALUE" not in raw_log and "999999999999" not in raw_log


# ---------------------------------------------------------------------------
# 3. Insights (publication_integrity, visibility, overtaken) & interests
# ---------------------------------------------------------------------------


def test_insights_publication_integrity_categories_visibility_and_overtaken(env):
    store, _ = env
    grant = "g" * 64
    p1, p2, p3 = ("1" * 64, "s1"), ("2" * 64, "s2"), ("3" * 64, "s3")
    dates = [f"2027-02-{d:02d}" for d in range(10, 17)]

    # Seed one issue per publication_integrity category across 7 consecutive days:
    # 10: None (no issue), 11: OK, 12: PARTIAL, 13: MISSING, 14: UNAPPROVED, 15: MISMATCH, 16: UNKNOWN
    store.commit(
        _snap_issue(
            "2027-02-11",
            grant=grant,
            ids=[p1[0], p2[0]],
            seals=[p1[1], p2[1]],
            approved_pairs=[p1, p2],
            expected_pairs=[p1, p2],
        ),
        _snap_issue(
            "2027-02-12",
            grant=grant,
            ids=[p1[0]],
            seals=[p1[1]],
            approved_pairs=[p1, p2],
            expected_pairs=[p1, p2],
        ),
        _snap_issue(
            "2027-02-13",
            grant=grant,
            ids=[],
            seals=[],
            approved_pairs=[p1],
            expected_pairs=[p1],
        ),
        _snap_issue(
            "2027-02-14",
            grant=grant,
            ids=[p3[0]],
            seals=[p3[1]],
            approved_pairs=[p1],
            expected_pairs=[p1],
        ),
        _snap_issue(
            "2027-02-15",
            grant=grant,
            ids=[p2[0], p1[0]],
            seals=[p2[1], p1[1]],
            approved_pairs=[p1, p2],
            expected_pairs=[p1, p2],
        ),
        _snap_issue(
            "2027-02-16",
            grant=grant,
            ids=[p1[0]],
            seals=[p1[1]],
            approved_pairs=[p1],
            expected_pairs=[p1],
            tamper_digest=True,
        ),
    )

    data = insights.aggregate(store, dates, grant)
    by_day = {d["day"]: d for d in data["days"]}
    assert {d: by_day[d]["publication_integrity"] for d in dates} == {
        "2027-02-10": None,
        "2027-02-11": "OK",
        "2027-02-12": "PARTIAL",
        "2027-02-13": "MISSING",
        "2027-02-14": "UNAPPROVED",
        "2027-02-15": "MISMATCH",
        "2027-02-16": "UNKNOWN",
    }
    assert by_day["2027-02-11"]["published"] == 2
    assert by_day["2027-02-10"]["published"] is None

    # attach_visibility: published vs visible when 1 of 2 articles on 02-11 was hidden;
    # UNKNOWN issue day (02-16) still gets numeric visible=0, unissued day (02-10) gets None.
    listing = [
        dict(id=p1[0], date="2027-02-11"),
        dict(id="feat", date="2027-02-11", private_feature=True),
    ]
    insights.attach_visibility(data, listing)
    assert data["visible_total"] == 2
    assert by_day["2027-02-10"]["visible"] is None
    assert (by_day["2027-02-11"]["published"], by_day["2027-02-11"]["visible"]) == (2, 2)
    assert by_day["2027-02-11"]["features"] == 1
    assert by_day["2027-02-16"]["visible"] == 0

    # overtaken(): detects newly published APPROVED rows and newly activated question attachments.
    approved_row = dict(sk=p1[0], state="APPROVED")
    hidden_row = dict(sk=p1[0], state="HIDDEN")
    empty_issued = dict(ids=set(), question_updates=set())
    assert insights.overtaken([approved_row], empty_issued, []) is False
    assert insights.overtaken([approved_row], dict(ids={p1[0]}, question_updates=set()), []) is True
    assert insights.overtaken([approved_row], empty_issued, [dict(id=p1[0])]) is True
    assert insights.overtaken([hidden_row], dict(ids={p1[0]}, question_updates=set()), []) is False

    q_pending = dict(
        sk=p2[0],
        grant=grant,
        due="2027-02-11",
        listed="2027-02-11",
        state="PUBLISHED",
        with_question=False,
        revision=2,
        published_revision=2,
        published_at=1000,
        approved_at=2000,
        review_until=3000,
        evidence=dict(
            facts=["Fictional fact."],
            original_title="Title",
            source_version="1v1",
            reference="ref",
            claims=[],
        ),
        item=dict(
            id=p2[0],
            title="記事",
            summary="要約",
            explanation="解説",
            focus="着眼点",
            discussion="問い",
            url="https://arxiv.org/abs/2702.00001v1",
            source="arXiv",
            primary=1,
            related=[],
            relation="基礎",
            strength="中",
            why="理由",
            question={"choices": ["a"]},
        ),
    )
    bind_draft(q_pending)
    q_pending["seal"] = article_seal(q_pending)
    q_pending["question_approval"] = question_approval(q_pending, 1000, "2027-02-12")
    assert insights.overtaken([q_pending], empty_issued, [dict(id=p2[0], question=None)]) is False
    assert insights.overtaken([q_pending], dict(ids=set(), question_updates={p2[0]}), []) is True
    assert (
        insights.overtaken([q_pending], empty_issued, [dict(id=p2[0], question={"choices": ["a"]})])
        is True
    )
    q_activated = dict(
        q_pending,
        question_approval=question_approval(q_pending, 1000, "2027-02-12", activated_revision=3),
    )
    assert insights.overtaken([q_activated], dict(ids=set(), question_updates={p2[0]}), []) is False

    # monitor_note never echoes unknown raw text.
    assert "SECRET_TRACE" not in insights.monitor_note("SECRET_TRACE", {})


def test_interests_summary_expiry_scope_and_private_feature_boundaries(env, monkeypatch):
    store, clock = env
    start(env)
    permit = runtime.active(store, clock.now())
    desk = Desk(store, clock, permit)
    now = clock.now()
    now_s = int(now.timestamp())

    a1 = dict(id="1" * 64, date="2027-02-08", version=1, title="Article 1", primary=3)
    a2 = dict(id="2" * 64, date="2027-02-08", version=1, title="Article 2", primary=1)
    a3 = dict(id="3" * 64, date="2027-02-08", version=1, title="Article 3", primary=3)
    a_exp = dict(id="4" * 64, date="2027-02-08", version=1, title="Expired", primary=2)
    a_zero = dict(id="5" * 64, date="2027-02-08", version=1, title="Zero", primary=4)
    a_priv = dict(
        id="6" * 64,
        date="2027-02-08",
        version=1,
        title="Private",
        primary=1,
        private_feature=True,
    )
    listing = [a1, a2, a3, a_exp, a_zero, a_priv]

    def stat_row(item, count, expires_at):
        return dict(
            pk="STATS",
            sk=interests._key(desk, item["id"], public_version(item)),
            count=count,
            expires_at=expires_at,
        )

    stats = [
        stat_row(a1, 2, now_s + 1),  # exact active boundary (> now)
        stat_row(a2, 5, now_s + 60),
        stat_row(a3, 3, now_s + 60),
        stat_row(a_exp, 4, now_s),  # exact expired boundary (== now -> excluded)
        stat_row(a_zero, 0, now_s + 60),  # zero count -> excluded
        stat_row(a_priv, 9, now_s + 60),  # private_feature -> excluded
        dict(pk="STATS", sk="2027-02-08#other", views=10, count=99, expires_at=now_s + 60),
    ]

    result = interests.summary(desk, listing, stats, now)
    assert result["scope"] == "daily"
    assert [(a["entry_id"], a["count"]) for a in result["articles"]] == [
        (a1["id"], 2),
        (a2["id"], 5),
        (a3["id"], 3),
    ]
    # Sorted by primary lecture number: primary=1 (5), primary=3 (2+3=5).
    assert result["lectures"] == [dict(primary=1, count=5), dict(primary=3, count=5)]


def test_interests_state_rejects_plain_early_store(isolated):
    store, clock = isolated
    permit = runtime.active(store, clock.now())
    desk = Desk(store, clock, permit)
    with pytest.raises(ApiError) as exc:
        interests.state(desk, clock, "reader-1", "a" * 64, "v1")
    assert (exc.value.status, exc.value.code) == (403, "FORBIDDEN")

    # Manual/early scope label in interests.summary.
    res = interests.summary(desk, [], [], clock.now())
    assert res == dict(scope="manual", articles=[], lectures=[])
