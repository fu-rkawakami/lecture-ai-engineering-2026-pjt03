"""Make bounded pages and check coverage without ever depending on RSS item order."""

from collections.abc import Iterator
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from pjt03.collection.feed import Batch
from pjt03.common.clock import EPOCH
from pjt03.common.config import digest, encoded

# Reserve room for the DynamoDB attribute overhead and the page key.
PAGE_BYTES = 180 * 1024


def pages(batch: Batch) -> Iterator[dict]:
    page = {"items": [], "url_hashes": []}
    used = 0
    for kind, values in (("items", batch.items), ("url_hashes", sorted(batch.url_hashes))):
        for value in values:
            size = len(encoded(value)) + 2
            if used + size > PAGE_BYTES:
                yield page
                page = {"items": [], "url_hashes": []}
                used = 0
            page[kind].append(value)
            used += size
    if used:
        yield page


def manifest(parts: list[dict]) -> str:
    return digest(encoded([digest(encoded(p)) for p in parts]))


def eastern_day(ms: int):
    return (EPOCH + timedelta(milliseconds=ms)).astimezone(ZoneInfo("America/New_York")).date()


def missing_issue(
    previous_ms: int | None,
    current_ms: int,
    fetched_at: datetime,
    weekdays: tuple[int, ...],
    *,
    received: int | None = None,
) -> bool:
    """A daily feed can replace every URL. Never infer a missing issue from that alone."""
    eastern = ZoneInfo("America/New_York")
    issue = eastern_day(current_ms)
    today = fetched_at.astimezone(eastern).date()
    expected = next(
        today - timedelta(days=i)
        for i in range(7)
        if (today - timedelta(days=i)).weekday() in weekdays
    )
    off_day_empty = today.weekday() not in weekdays and issue == today and received == 0
    if issue != expected and not off_day_empty:
        return True
    if previous_ms is None:
        return False
    prior = eastern_day(previous_ms)
    if issue < prior or (issue - prior).days > 7:
        return True
    return any(
        (prior + timedelta(days=i)).weekday() in weekdays for i in range(1, (issue - prior).days)
    )


def daily_status(batch: Batch, fetched_at: datetime, gap: bool) -> str | None:
    if batch.channel_at is None:
        return None
    if gap:
        return "GAP_SUSPECTED"
    today = fetched_at.astimezone(ZoneInfo("America/New_York")).date()
    if today.weekday() not in batch.issue_weekdays:
        return "OFF_DAY"
    if batch.counts["received"] == 0:
        return "EMPTY"
    return "PUBLISHED"


def coverage(
    batch: Batch, prior: dict, previous_urls: set[str], start: int, fetched_at: datetime
) -> tuple[int, bool]:
    overlap = len(previous_urls & batch.url_hashes)
    if batch.channel_at is not None:
        return overlap, batch.uncertain or missing_issue(
            prior.get("channel_at"),
            batch.channel_at,
            fetched_at,
            batch.issue_weekdays,
            received=batch.counts["received"],
        )
    if batch.uncertain:
        return overlap, True
    if batch.oldest_at is None:
        return overlap, False
    if not prior:
        return overlap, batch.oldest_at > start
    # An old pinned item can overlap even if the previous leading entries rolled off.
    last = prior["newest_at"]
    stale_only = batch.newest_at > last and not any(
        batch.published[aid] >= last for aid in previous_urls & batch.url_hashes
    )
    return overlap, batch.oldest_at > last or not overlap or stale_only
