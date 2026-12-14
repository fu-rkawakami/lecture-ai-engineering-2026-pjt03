"""Decide once per wake-up. No sleeping or implicit retries inside transports."""

from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

from pjt03.common.clock import millis

LEASE_MS = 780_000
MAX_ATTEMPTS = 3
TICK_MS = 900_000
WORK_SECONDS = 600
TIMEOUT_MARGIN = 120
WAIT_REVIEW_MS = 24 * 3600_000
TERMINAL = {"DONE", "FAILED", "MISSED"}


@dataclass(frozen=True)
class Failure:
    reason: str
    temporary: bool = False
    block: bool = False
    unknown: bool = False
    cause: str = "unknown"


def http_failure(status: int) -> Failure | None:
    if status in (200, 304):
        return None
    if status in (401, 403, 451):
        return Failure("FETCH_REFUSED", block=True)
    if status in (408, 429, 500, 502, 503, 504):
        return Failure("TEMPORARY_FAILURE", temporary=True)
    return Failure("FETCH_CONFIG_ERROR", block=True)


def retry_after_ms(header: str | None, received_ms: int) -> int:
    if header is None:
        return 0
    header = header.strip()
    if header.isascii() and header.isdigit() and len(header) <= 12:
        return received_ms + 1000 * int(header)
    try:
        when = parsedate_to_datetime(header)
        if when.tzinfo is None:
            # HTTP permits the obsolete UTC asctime format, not arbitrary naive dates.
            datetime.strptime(header, "%a %b %d %H:%M:%S %Y")
            when = when.replace(tzinfo=UTC)
        return millis(when)
    except ValueError, OverflowError, IndexError, TypeError:
        raise ValueError("invalid Retry-After") from None


def next_tick(now_ms: int, allowed_ms: int) -> int:
    return max(now_ms // TICK_MS + 1, (allowed_ms + TICK_MS - 1) // TICK_MS) * TICK_MS


def can_retry(now_ms: int, min_interval_ms: int, next_slot_at: int, end_at: int) -> bool:
    return now_ms < end_at and now_ms + min_interval_ms <= next_slot_at
