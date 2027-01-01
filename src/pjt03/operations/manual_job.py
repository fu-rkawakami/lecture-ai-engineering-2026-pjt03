"""Dedicated Lambda entry point for one explicit manual OpenAI editorial run."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
from contextlib import closing
from datetime import UTC, datetime, timedelta
from typing import Any

from pjt03.adapters import models
from pjt03.adapters.dynamo import Store
from pjt03.common.clock import JST, Clock, millis, utc
from pjt03.common.config import Hold, OperationsLedger, digest, encoded
from pjt03.common.diagnostics import (
    emit_job_exception_log,
    job_log_scope,
    safe_elapsed_ms,
    safe_job_reason,
)
from pjt03.common.rehearsal import RETENTION
from pjt03.daily import early, jobs
from pjt03.daily.desk import Desk
from pjt03.operations import bulletin_updates, cloud_updates, discovery, manual, runtime, shared_run
from pjt03.operations.shared_io import SEND_MARGIN, SEND_SECONDS, Inputs, isolated
from pjt03.reader.contract import ApiError

SEND_KEY = ("MANUAL#SETUP", "SEND")
SETTLE_SECONDS = int(SEND_MARGIN.total_seconds()) - SEND_SECONDS  # 60s
_HEX64 = re.compile(r"[0-9a-f]{64}", re.ASCII)
_OPENAI_ARN = re.compile(
    r"arn:aws:secretsmanager:us-east-1:[0-9]{12}:secret:pjt03-course-editorial/openai-api-key-[A-Za-z0-9]{6}",
    re.ASCII,
)
_ALLOWED_STATES = frozenset({"DONE", "PARTIAL", "WAITING", "FAILED", "DENIED"})


def _result(state: str, reason: str = "") -> dict[str, str]:
    safe_state = state if state in _ALLOWED_STATES else "FAILED"
    return {"state": safe_state, "reason": reason}


def _config() -> tuple[OperationsLedger, str]:
    settings = runtime.ledger()
    if (
        settings != OperationsLedger("early")
        or os.environ.get("MANUAL_ENABLED") != "true"
        or os.environ.get("LIVE_ENABLED") != "false"
    ):
        raise Hold("CONFIG_INVALID")
    owner = os.environ.get("OWNER_SUB", "")
    arn = os.environ.get("OPENAI_SECRET_ARN", "")
    if not owner or not _OPENAI_ARN.fullmatch(arn):
        raise Hold("CONFIG_INVALID")
    return settings, owner


def _token(event: object) -> str:
    if type(event) is not dict or set(event) != {"token"}:
        raise Hold("INVALID_ARGS")
    token = event["token"]
    if type(token) is not str or not _HEX64.fullmatch(token):
        raise Hold("INVALID_ARGS")
    return token


def _check_send_window(send_until: object, now: datetime) -> datetime:
    if type(send_until) is not int or send_until <= 0:
        raise Hold("PERMISSION_DENIED")
    now_utc = utc(now)
    send_end = datetime.fromtimestamp(send_until, UTC)
    if (
        now_utc.astimezone(JST).date() != send_end.astimezone(JST).date()
        or now_utc + SEND_MARGIN >= send_end
    ):
        raise Hold("PERMISSION_CHANGED")
    return send_end


def _verify_send_row(
    base: Store,
    token: str,
    now: datetime,
    run: manual.Run,
) -> tuple[dict[str, Any], datetime]:
    row = base.get(*SEND_KEY)
    if not row:
        raise Hold("PERMISSION_DENIED")
    stored_hash = row.get("token_hash")
    expected_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    if (
        type(stored_hash) is not str
        or not _HEX64.fullmatch(stored_hash)
        or not hmac.compare_digest(stored_hash, expected_hash)
    ):
        raise Hold("PERMISSION_DENIED")
    owner_setup = run.check()
    if (
        row.get("run_id") != run.marker["run_id"]
        or type(row.get("marker_revision")) is not int
        or row.get("marker_revision") != run.marker["revision"]
        or type(row.get("owner_revision")) is not int
        or row.get("owner_revision") != owner_setup["revision"]
        or type(row.get("manual_now")) is not str
        or row.get("manual_now") != run.marker["manual_now"]
    ):
        raise Hold("PERMISSION_CHANGED")
    send_until = row.get("send_until")
    expires_at = row.get("expires_at")
    if type(expires_at) is not int or type(send_until) is not int or expires_at != send_until:
        raise Hold("PERMISSION_CHANGED")
    send_end = _check_send_window(send_until, now)
    return dict(row), send_end


def _retention_until(
    store: Store, real_now: datetime, due: Any, slot: str, binding: dict
) -> datetime:
    """Compute Inputs.until from saved material retention_until, distinct from send_until."""
    ends: list[int] = []
    for page in store.query("INBOX#cs.IR", f"ITEM#{slot}#"):
        if type(end := page.get("retention_until")) is int:
            ends.append(end)
    board = store.get(discovery.BOARD, due.isoformat())
    if type(end := board.get("retention_until")) is int:
        ends.append(end)
    if bulletin_updates.scopes(binding, due):
        marker = store.get("BULLETINS", due.isoformat())
        parts = marker.get("parts", 1)
        if type(parts) is int and 1 <= parts <= 90:
            for idx in range(parts):
                part = store.get("CACHE", bulletin_updates._part_key(marker["snapshot"], idx))
                if type(end := part.get("retention_until")) is int:
                    ends.append(end)
    if cloud_updates.scope(binding, due) is not None:
        marker = store.get("CLOUD_NOTES", due.isoformat())
        cached = store.get("CACHE", marker["snapshot"])
        if type(end := cached.get("retention_until")) is int:
            ends.append(end)
    if ends:
        return datetime.fromtimestamp(min(ends), UTC)
    return utc(real_now) + RETENTION


def _check_prerequisites(store: Store, permit: Any, sim_now: datetime, run: manual.Run) -> tuple:
    if sim_now.date() != run.day or sim_now.time() < early.EDITORIAL:
        raise Hold("WINDOW_CLOSED")
    due = run.day + timedelta(days=1)
    slot = run.day.isoformat()
    binding = store.get("SETUP", "READY")
    plan = binding.get("discovery_plan")
    if not plan:
        raise Hold("NOT_READY")
    inbox = store.get("INBOX#cs.IR", "RUN#" + slot)
    if (
        inbox.get("status") != "DONE"
        or inbox.get("grant") != permit.grant
        or inbox.get("purpose") != "early"
        or inbox.get("day") != slot
    ):
        raise Hold("NOT_READY")
    board = store.get(discovery.BOARD, due.isoformat())
    if (
        not board
        or board.get("grant") != permit.grant
        or board.get("plan") != digest(encoded(plan))
        or board.get("refresh_papers")
        or board.get("expires_at", 0) * 1000 <= millis(sim_now)
        or discovery._manual_papers_missing(store, binding, due, existing=board)
    ):
        raise Hold("NOT_READY")
    if bulletin_updates.scopes(binding, due):
        bulletins = store.get("BULLETINS", due.isoformat())
        if bulletins.get("state") != "DONE" or bulletins.get("grant") != permit.grant:
            raise Hold("NOT_READY")
    if cloud_updates.scope(binding, due) is not None:
        notes = store.get("CLOUD_NOTES", due.isoformat())
        if notes.get("state") != "DONE" or notes.get("grant") != permit.grant:
            raise Hold("NOT_READY")
    return due, slot, binding


def _remaining_seconds(context: Any) -> float | None:
    if context is None:
        return None
    fn = getattr(context, "get_remaining_time_in_millis", None)
    if not callable(fn):
        return None
    ms = fn()
    if type(ms) not in (int, float):
        return 0.0
    return ms / 1000.0


def _make_send(
    base: Store,
    clock: Clock,
    run: manual.Run,
    expected_send_row: dict[str, Any],
    context: Any,
    *,
    connection_factory: Any = None,
):
    secret: list[str] = []

    def send(route, payload: bytes) -> models.WireReply:
        if route.provider != "openai":
            raise Hold("ROUTE_DENIED")
        if not secret:
            secret.append(runtime._fetch_secret("openai"))
        current_row = base.get(*SEND_KEY)
        if current_row != expected_send_row:
            return models.WireReply(0, {})
        now_utc = utc(clock.now())
        try:
            _check_send_window(expected_send_row["send_until"], now_utc)
            owner_setup = run.check()
            if owner_setup["revision"] != expected_send_row["owner_revision"]:
                return models.WireReply(0, {})
        except Hold, ApiError:
            return models.WireReply(0, {})
        timeout_s = float(SEND_SECONDS)
        if (rem_s := _remaining_seconds(context)) is not None:
            if rem_s <= float(SEND_SECONDS + SETTLE_SECONDS):
                return models.WireReply(0, {})
            timeout_s = min(timeout_s, rem_s - float(SETTLE_SECONDS))
        headers = models.openai_headers(secret[0])
        return models._send_http_direct(
            route, headers, payload, connection_factory, timeout_s=timeout_s
        )

    return send


def execute(
    base: Store,
    clock: Clock,
    event: object,
    context: Any = None,
    *,
    connection_factory: Any = None,
) -> dict[str, str]:
    settings, owner = _config()
    if base.settings != settings or base.table != settings.table:
        raise Hold("PURPOSE_DENIED")
    token = _token(event)
    now = clock.now()
    run = manual.current(base, clock, owner)
    if run is None:
        return _result("DENIED", "NOT_CONFIGURED")
    expected_row, send_end = _verify_send_row(base, token, now, run)
    store, sim, permit = shared_run.session(run)
    sim_now = sim.now().astimezone(JST)
    due, slot, binding = _check_prerequisites(store, permit, sim_now, run)
    # Clamp send_until to Lambda remaining time so Transport.check_send blocks before reserve.
    effective_send_until = send_end
    if (rem_s := _remaining_seconds(context)) is not None:
        if rem_s <= float(SEND_SECONDS + SETTLE_SECONDS):
            return _result("WAITING", "TIME_SLICE")
        effective_send_until = min(effective_send_until, utc(now) + timedelta(seconds=rem_s))
    material_until = _retention_until(store, now, due, slot, binding)
    batch = Inputs(
        as_of=sim_now,
        until=material_until,
        send=_make_send(
            base, clock, run, expected_row, context, connection_factory=connection_factory
        ),
        send_until=effective_send_until,
    )
    desk = Desk(store, sim, permit)
    with isolated(store, sim, batch):
        night = jobs._night(desk, due)
    state = night.get("state", "FAILED")
    reason = night.get("reason", "")
    if not isinstance(reason, str):
        reason = ""
    if reason and reason != safe_job_reason(Hold(reason)):
        reason = "UNEXPECTED"
    return _result(state, reason)


def handler(event: object, context: Any) -> dict[str, str]:
    clock = Clock()
    began = clock.monotonic()
    with job_log_scope():
        try:
            settings, _ = _config()
            with closing(runtime.client("dynamodb")) as db:
                return execute(Store(db, settings), clock, event, context)
        except (Hold, ApiError) as exc:
            reason = exc.code if isinstance(exc, ApiError) else safe_job_reason(exc)
            emit_job_exception_log(
                exc,
                stage="job",
                purpose="early",
                elapsed_ms=safe_elapsed_ms(began, clock.monotonic()),
            )
            return _result("DENIED", reason)
        except Exception as exc:
            emit_job_exception_log(
                exc,
                stage="job",
                purpose="early",
                elapsed_ms=safe_elapsed_ms(began, clock.monotonic()),
            )
            return _result("FAILED", "UNEXPECTED")
