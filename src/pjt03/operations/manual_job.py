"""Dedicated Lambda entry point for one explicit manual OpenAI editorial run."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
from contextlib import closing
from datetime import UTC, datetime, timedelta
from time import monotonic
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
from pjt03.daily import early, jobs
from pjt03.daily.calls import Pause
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
        or not os.environ.get("OWNER_SUB")
        or not _OPENAI_ARN.fullmatch(os.environ.get("OPENAI_SECRET_ARN", ""))
    ):
        raise Hold("CONFIG_INVALID")
    return settings, os.environ["OWNER_SUB"]


def _token(event: object) -> str:
    if (
        type(event) is not dict
        or set(event) != {"token"}
        or type(event["token"]) is not str
        or not _HEX64.fullmatch(event["token"])
    ):
        raise Hold("INVALID_ARGS")
    return event["token"]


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
    base: Store, token: str, now: datetime, run: manual.Run
) -> tuple[dict[str, Any], datetime]:
    row = base.get(*SEND_KEY)
    stored_hash = row.get("token_hash")
    expected_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    if (
        type(stored_hash) is not str
        or not _HEX64.fullmatch(stored_hash)
        or not hmac.compare_digest(stored_hash, expected_hash)
    ):
        raise Hold("PERMISSION_DENIED")
    owner_setup = run.check()
    send_until, expires_at = row.get("send_until"), row.get("expires_at")
    if (
        row.get("run_id") != run.marker["run_id"]
        or type(row.get("marker_revision")) is not int
        or row["marker_revision"] != run.marker["revision"]
        or type(row.get("owner_revision")) is not int
        or row["owner_revision"] != owner_setup["revision"]
        or type(row.get("manual_now")) is not str
        or row["manual_now"] != run.marker["manual_now"]
        or type(expires_at) is not int
        or type(send_until) is not int
        or expires_at != send_until
    ):
        raise Hold("PERMISSION_CHANGED")
    return dict(row), _check_send_window(send_until, now)


def _prepare_inputs(store: Store, permit: Any, sim_now: datetime, run: manual.Run):
    """Evaluate prerequisites and material retention once under the manual policy_day."""
    if sim_now.date() != run.day or sim_now.time() < early.EDITORIAL:
        raise Hold("WINDOW_CLOSED")
    due = run.day + timedelta(days=1)
    slot = run.day.isoformat()
    binding = store.get("SETUP", "READY")
    plan = binding.get("discovery_plan")
    if not plan:
        raise Hold("NOT_READY")
    cloud_active = cloud_updates.scope(binding, due)
    feed_rules = binding.get("feed_rules") or {}
    allowed_feeds = {cloud_active[0]} if cloud_active is not None else set()
    # Refuse settings that would fetch, auto-discover, or write SETUP/EVIDENCE#*.
    if (
        binding.get("record_grants")
        or binding.get("fulltext_grants")
        or (set(feed_rules) - allowed_feeds)
    ):
        raise Hold("PERMISSION_DENIED")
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
    if board.get("record_versions") or any(
        "document" in req.get("rights", {}) or (req.get("draft") and req.get("status") == "PENDING")
        for req in board.get("requests", ())
    ):
        raise Hold("PERMISSION_DENIED")

    ends: list[int] = []
    for page in store.query("INBOX#cs.IR", f"ITEM#{slot}#"):
        if type(end := page.get("retention_until")) is int:
            ends.append(end)
    if type(end := board.get("retention_until")) is int:
        ends.append(end)
    if bulletin_updates.scopes(binding, due):
        bulletins = store.get("BULLETINS", due.isoformat())
        if bulletins.get("state") != "DONE" or bulletins.get("grant") != permit.grant:
            raise Hold("NOT_READY")
        parts = bulletins.get("parts", 1)
        if type(parts) is not int or not 1 <= parts <= 90:
            raise Hold("NOT_READY")
        for idx in range(parts):
            part = store.get("CACHE", bulletin_updates._part_key(bulletins["snapshot"], idx))
            if type(end := part.get("retention_until")) is int:
                ends.append(end)
    if cloud_active is not None:
        notes = store.get("CLOUD_NOTES", due.isoformat())
        if notes.get("state") != "DONE" or notes.get("grant") != permit.grant:
            raise Hold("NOT_READY")
        cached = store.get("CACHE", notes["snapshot"])
        if type(end := cached.get("retention_until")) is int:
            ends.append(end)
    if not ends:
        raise Hold("NOT_READY")
    return due, datetime.fromtimestamp(min(ends), UTC)


def _remaining_seconds(context: Any) -> float | None:
    fn = getattr(context, "get_remaining_time_in_millis", None)
    if not callable(fn):
        return None
    ms = fn()
    return 0.0 if type(ms) not in (int, float) else ms / 1000.0


def _make_verifier(base: Store, clock: Clock, run: manual.Run, expected_row: dict, context: Any):
    def verify_send() -> None:
        if (rem_s := _remaining_seconds(context)) is not None and rem_s <= float(
            SEND_SECONDS + SETTLE_SECONDS
        ):
            raise Pause("TIME_SLICE")
        try:
            if base.get(*SEND_KEY) != expected_row:
                raise Hold("PERMISSION_CHANGED")
            _check_send_window(expected_row["send_until"], utc(clock.now()))
            if run.check()["revision"] != expected_row["owner_revision"]:
                raise Hold("PERMISSION_CHANGED")
        except Hold, ApiError:
            raise Pause("PERMISSION_CHANGED") from None

    return verify_send


def _make_send(
    base: Store,
    clock: Clock,
    run: manual.Run,
    expected_row: dict[str, Any],
    context: Any,
    *,
    connection_factory: Any = None,
):
    secret: list[str] = []

    def send(route, payload: bytes) -> models.WireReply:
        started = monotonic()
        budget_s = float(SEND_SECONDS)
        if (rem_s := _remaining_seconds(context)) is not None:
            if rem_s <= float(SEND_SECONDS + SETTLE_SECONDS):
                return models.WireReply(0, {})
            budget_s = min(budget_s, rem_s - float(SETTLE_SECONDS))
        end_mono = started + budget_s
        if route.provider != "openai":
            raise Hold("ROUTE_DENIED")
        if not secret:
            secret.append(runtime._fetch_secret("openai"))
        try:
            if base.get(*SEND_KEY) != expected_row:
                return models.WireReply(0, {})
            _check_send_window(expected_row["send_until"], utc(clock.now()))
            if run.check()["revision"] != expected_row["owner_revision"]:
                return models.WireReply(0, {})
        except Hold, ApiError:
            return models.WireReply(0, {})
        if monotonic() >= end_mono:
            return models.WireReply(0, {})
        headers = models._headers({"Authorization": f"Bearer {secret[0]}"})
        return models._send_http(
            route,
            headers,
            payload,
            connection_factory,
            direct=True,
            end_mono=end_mono,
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
    # Evaluate prerequisites and retention inside isolated(None) so policy_day is manual.
    with isolated(store, sim, None):
        due, material_until = _prepare_inputs(store, permit, sim_now, run)
    effective_send_until = send_end
    if (rem_s := _remaining_seconds(context)) is not None:
        if rem_s <= float(SEND_SECONDS + SETTLE_SECONDS):
            return _result("WAITING", "TIME_SLICE")
        effective_send_until = min(effective_send_until, utc(now) + timedelta(seconds=rem_s))
    batch = Inputs(
        as_of=sim_now,
        until=material_until,
        send=_make_send(
            base, clock, run, expected_row, context, connection_factory=connection_factory
        ),
        send_until=effective_send_until,
        verify_send=_make_verifier(base, clock, run, expected_row, context),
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
