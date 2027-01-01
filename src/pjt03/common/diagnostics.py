"""Allowlisted Phase 1A structured diagnostics for fetch trials and worker failures.

No URLs, response payloads, headers, exception messages, tracebacks, or free text
are ever stored or emitted. Logging failures never alter caller outcomes.
"""

from __future__ import annotations

import json
import logging
import math
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic

from pjt03.common.config import ConfigError, Hold
from pjt03.common.result import RUN_REASONS, diagnostic

DETAIL_CODES: frozenset[str] = frozenset(
    {
        "REHEARSAL_NO_INPUT",
        "TRANSPORT",
        "HTTP_STATUS",
        "INVALID_FORMAT",
        "UNCLASSIFIED",
    }
)
ALLOWED_SOURCES: frozenset[str] = frozenset({"arxiv", "durability", "hf_hub"})
ALLOWED_PURPOSES: frozenset[str] = frozenset({"daily", "early", "candidate", "rehearsal"})
ALLOWED_STAGES: frozenset[str] = frozenset({"fetch", "job", "morning"})
ALLOWED_STATUSES: frozenset[str] = frozenset(
    {"DONE", "EMPTY", "PARTIAL", "HELD", "FAILED", "INVALID_RESPONSE", "SETTLED", "UNKNOWN"}
)
# Safe fixed reason codes from docs/detailed-design/01-common.md and existing modules.
SAFE_REASON_CODES: frozenset[str] = RUN_REASONS | frozenset(
    {
        "INVALID_DATE",
        "MATERIAL_UNAVAILABLE",
        "PERMISSION_DENIED",
        "PERMISSION_CHANGED",
        "REGISTER_UNAVAILABLE",
        "ROUTE_DENIED",
        "EDIT_CLOSED",
        "DUPLICATE_EVENT",
        "DRAFT_LIMIT",
        "UNCHECKED_TEXT",
        "BAD_REFERENCE",
        "EVIDENCE_REQUIRED",
        "CONTRADICTION",
        "PREMISE_REQUIRED",
        "INVALID_INFERENCE",
        "NUMBER_MISMATCH",
        "RESERVATION_CONFLICT",
        "RESERVATION_DAY_CHANGED",
        "ALREADY_SETTLED",
        "USAGE_UNKNOWN",
        "RETRY_BLOCKED",
        "INVALID_OUTCOME",
        "BUDGET_BLOCKED",
        "BILLING_BLOCKED",
        "AUTH_BLOCKED",
        "ROUTE_BLOCKED",
        "MISSING_KEY",
        "INTERVAL",
        "INCOMPLETE_MAX_OUTPUT_TOKENS",
        "INCOMPLETE_MAX_TOOL_CALLS",
        "INCOMPLETE_CONTENT_FILTER",
        "RESPONSE_INCOMPLETE",
        "RESPONSE_ERROR",
        "MODEL_MISMATCH",
        "USAGE_INVALID",
        "CACHE_USAGE",
        "OUTPUT_SHAPE",
        "EMPTY_RESPONSE_UNKNOWN",
        "UNEXPECTED_OUTPUT",
        "CALL_INCOMPLETE",
        "ACTION_MISMATCH",
        "NO_SEARCH",
        "COST_OVERRUN",
        "INVALID_RESPONSE",
        "STALE_ISSUE",
        "EMPTY_UNCONFIRMED",
        "STORE_UNAVAILABLE",
        "RECOVERY_UNAVAILABLE",
        "AWAITING_PRIMARY",
        "DISCOVERY_PARTIAL",
        "INVALID_OUTPUT",
        "EVIDENCE_CHANGED",
        "ACCOUNT_MISMATCH",
        "INVALID_ARGS",
        "OUTPUT_ERROR",
        "DEADLINE_PASSED",
        "CLOUD_UNCONFIRMED",
        "COURSE_INDEX_UNAVAILABLE",
        "BUDGET_LIMIT",
        "EXCLUSION_MISMATCH",
        "MANIFEST_MISMATCH",
        "MISSING_EXCLUSIONS",
        "NOT_INITIALIZED",
        "NOT_READY",
        "ALREADY_INITIALIZED",
        "ALREADY_STARTED",
        "CONTINUATION_DENIED",
        "INVALID_SOURCE",
        "INVALID_SOURCE_URL",
        "INVALID_TIME",
        "INVALID_PERMISSION",
        "INVALID_PRIOR",
        "INVALID_RECEIPT",
        "INVALID_RELEASE_DAY",
    }
)

LOG_MAX_BYTES = 1024
_DAY_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", re.ASCII)
_TS_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$", re.ASCII)
_ALLOWED_KEYS = frozenset(
    {
        "timestamp",
        "purpose",
        "target_day",
        "stage",
        "source_id",
        "status",
        "reason",
        "detail",
        "attempt_no",
        "elapsed_ms",
        "error_type",
        "module",
        "function",
        "line",
    }
)
# Optional fields dropped in order if a serialized line would exceed LOG_MAX_BYTES.
_DROP_ORDER = (
    "elapsed_ms",
    "attempt_no",
    "target_day",
    "line",
    "function",
    "module",
    "error_type",
    "purpose",
    "source_id",
    "stage",
    "timestamp",
    "detail",
)

LOGGER = logging.getLogger("pjt03.common.diagnostics")
LOGGER.setLevel(logging.INFO)


@dataclass
class TrialDiagnostics:
    """Scoped detail collector for a single fetch trial."""

    _code: str | None = None
    _conflict: bool = False

    def record(self, code: str) -> None:
        if type(code) is not str or code not in DETAIL_CODES:
            self._conflict = True
            return
        if self._code is None:
            self._code = code
        elif self._code != code:
            self._conflict = True

    def is_rehearsal_missing(self) -> bool:
        return not self._conflict and self._code == "REHEARSAL_NO_INPUT"

    def resolve_failure_detail(self) -> str:
        if self._conflict or self._code is None:
            return "UNCLASSIFIED"
        return self._code


@dataclass
class JobLogScope:
    """Prevents double-emitting job exception logs across execute() and _invoke()."""

    logged: bool = False


_CURRENT_TRIAL: ContextVar[TrialDiagnostics | None] = ContextVar("pjt03_trial_diag", default=None)
_CURRENT_JOB: ContextVar[JobLogScope | None] = ContextVar("pjt03_job_log", default=None)


@contextmanager
def trial_diagnostics():
    state = TrialDiagnostics()
    token = _CURRENT_TRIAL.set(state)
    try:
        yield state
    finally:
        _CURRENT_TRIAL.reset(token)


@contextmanager
def job_log_scope():
    scope = JobLogScope()
    token = _CURRENT_JOB.set(scope)
    try:
        yield scope
    finally:
        _CURRENT_JOB.reset(token)


def record_detail(code: str) -> None:
    try:
        state = _CURRENT_TRIAL.get()
        if state is not None:
            state.record(code)
    except Exception:
        pass


def is_rehearsal_missing() -> bool:
    try:
        state = _CURRENT_TRIAL.get()
        return state.is_rehearsal_missing() if state is not None else False
    except Exception:
        return False


def safe_elapsed_ms(started: object, now_mono: object = None) -> int | None:
    if isinstance(started, bool) or not isinstance(started, (int, float)):
        return None
    try:
        end = monotonic() if now_mono is None else now_mono
        if isinstance(end, bool) or not isinstance(end, (int, float)):
            return None
        delta = end - started
        if not math.isfinite(delta) or delta < 0:
            return None
        return int(delta * 1000)
    except Exception:
        return None


def safe_job_reason(exc: Exception) -> str:
    if isinstance(exc, (Hold, ConfigError)):
        reason = getattr(exc, "reason", None)
        if type(reason) is str and reason in SAFE_REASON_CODES:
            return reason
    return "UNEXPECTED"


def _clean_entry(raw: dict[str, object]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, val in raw.items():
        if key not in _ALLOWED_KEYS or val is None:
            continue
        if key == "timestamp":
            if type(val) is str and _TS_RE.fullmatch(val):
                out[key] = val
        elif key == "purpose":
            if type(val) is str and val in ALLOWED_PURPOSES:
                out[key] = val
        elif key == "target_day":
            if type(val) is str and _DAY_RE.fullmatch(val):
                out[key] = val
        elif key == "stage":
            if type(val) is str and val in ALLOWED_STAGES:
                out[key] = val
        elif key == "source_id":
            if type(val) is str and val in ALLOWED_SOURCES:
                out[key] = val
        elif key == "status":
            if type(val) is str and val in ALLOWED_STATUSES:
                out[key] = val
        elif key == "reason":
            if type(val) is str and val in SAFE_REASON_CODES:
                out[key] = val
        elif key == "detail":
            if type(val) is str and val in DETAIL_CODES:
                out[key] = val
        elif key in ("attempt_no", "elapsed_ms", "line"):
            if type(val) is int and val >= 0:
                out[key] = val
        elif key == "error_type":
            if type(val) is str and val.isidentifier() and len(val) <= 64:
                out[key] = val
        elif key == "module":
            if (
                type(val) is str
                and val.startswith("pjt03.")
                and len(val) <= 128
                and all(part.isidentifier() for part in val.split("."))
            ):
                out[key] = val
        elif key == "function":
            if type(val) is str and val.isidentifier() and len(val) <= 64:
                out[key] = val
    return out


def format_log_line(raw: dict[str, object]) -> str:
    """Serialize allowlisted diagnostic fields into one UTF-8 JSON line <= 1,024 bytes."""
    entry = _clean_entry(raw)
    line = json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    if len(line.encode("utf-8")) + 1 <= LOG_MAX_BYTES:
        return line
    for key in _DROP_ORDER:
        if key in entry:
            del entry[key]
            line = json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
            if len(line.encode("utf-8")) + 1 <= LOG_MAX_BYTES:
                return line
    return "{}"


def _utc_stamp() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def emit_fetch_log(
    *,
    purpose: object = None,
    target_day: object = None,
    source_id: object,
    status: object,
    reason: object = "",
    detail: object = None,
    attempt_no: object = None,
    elapsed_ms: object = None,
) -> None:
    """Emit at most one sanitized log line at the end of a fetch trial."""
    try:
        success = type(status) is str and status in ("DONE", "EMPTY")
        payload: dict[str, object] = {
            "timestamp": _utc_stamp(),
            "purpose": purpose,
            "target_day": target_day,
            "stage": "fetch",
            "source_id": source_id,
            "status": status,
            "attempt_no": attempt_no,
            "elapsed_ms": elapsed_ms,
        }
        if not success:
            payload["reason"] = reason
            payload["detail"] = detail
        line = format_log_line(payload)
        if success:
            LOGGER.info(line)
        else:
            LOGGER.warning(line)
    except Exception:
        pass


def emit_job_exception_log(
    exc: Exception,
    *,
    stage: object = "job",
    purpose: object = None,
    target_day: object = None,
    elapsed_ms: object = None,
) -> None:
    """Emit at most one sanitized log line for a failed operations job."""
    try:
        scope = _CURRENT_JOB.get()
        if scope is not None:
            if scope.logged:
                return
            scope.logged = True
        reason = safe_job_reason(exc)
        payload: dict[str, object] = {
            "timestamp": _utc_stamp(),
            "purpose": purpose,
            "target_day": target_day,
            "stage": stage,
            "status": "FAILED",
            "reason": reason,
            "elapsed_ms": elapsed_ms,
        }
        if reason == "UNEXPECTED":
            payload.update(diagnostic(exc, "pjt03.operations.worker", "execute"))
        LOGGER.error(format_log_line(payload))
    except Exception:
        pass


def emit_hidden_article_log(
    exc: Exception | None, *, purpose: object = None, target_day: object = None
) -> None:
    """Report one published article that readers cannot open. Never identify it by its ID."""
    try:
        payload: dict[str, object] = {
            "timestamp": _utc_stamp(),
            "purpose": purpose,
            "target_day": target_day,
            "status": "HELD",
            "reason": "REVISION_MISMATCH",
        }
        if exc is not None:
            payload.update(diagnostic(exc, "pjt03.daily.desk", "_reader_approved"))
        LOGGER.warning(format_log_line(payload))
    except Exception:
        pass
