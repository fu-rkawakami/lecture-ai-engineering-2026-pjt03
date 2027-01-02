from datetime import UTC, date, datetime, time, timedelta
from time import monotonic
from zoneinfo import ZoneInfo

JST = ZoneInfo("Asia/Tokyo")
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
OBSERVE_AFTER = datetime(2026, 12, 13, 18, tzinfo=JST)
OBSERVE_START = datetime(2026, 12, 14, tzinfo=JST)
OBSERVE_THROUGH = datetime(2026, 12, 27, 18, tzinfo=JST)
CANDIDATE_START = datetime(2026, 12, 28, tzinfo=JST)
CANDIDATE_END = datetime(2027, 1, 25, tzinfo=JST)


def utc(dt: datetime) -> datetime:
    if dt.utcoffset() is None:
        raise ValueError("timezone required")
    return dt.astimezone(UTC)


def millis(dt: datetime) -> int:
    return (utc(dt) - EPOCH) // timedelta(milliseconds=1)


def moment(value) -> datetime | None:
    """The time of a saved number of milliseconds, or None if it is not one."""
    if type(value) is not int or value <= 0:
        return None
    try:
        return (EPOCH + timedelta(milliseconds=value)).astimezone(JST)
    except OverflowError, ValueError, OSError:
        return None


def earliest(*ends: int | None) -> int | None:
    """None is a permission without a closing date. It never stands for a missing value."""
    return min((end for end in ends if end is not None), default=None)


def closed(now: datetime, *ends: int | None) -> bool:
    end = earliest(*ends)
    return end is not None and millis(now) >= end


def ends_within(end: int | None, limit: int | None) -> bool:
    """Only a permission without a closing date may cover a grant without one."""
    if limit is None:
        return end is None
    return type(end) is int and 0 < end <= limit


def slot_id(dt: datetime) -> str:
    return utc(dt).strftime("%Y%m%dT%H%MZ")


def observation_day(published_at: datetime) -> date:
    local = utc(published_at).astimezone(JST)
    return local.date() + timedelta(days=local.time() > time(18))


def morning_times(day: date) -> tuple[datetime, datetime]:
    """Scheduled release and inclusive approval cutoff in Japan."""
    release = datetime.combine(day, time(7), JST)
    return release, release - timedelta(minutes=15)


def edition_day(slot: datetime) -> date:
    return utc(slot).astimezone(JST).date() + timedelta(days=1)


def schedule(at: datetime, hours_jst: tuple[int, ...]) -> tuple[datetime, datetime]:
    """The most recent source slot and its exclusive end, irrespective of invocation lag."""
    at = utc(at)
    today = at.astimezone(JST).date()
    starts = [
        datetime.combine(today + timedelta(days=d), time(hour), JST).astimezone(UTC)
        for d in (-1, 0, 1)
        for hour in sorted(hours_jst)
    ]
    return max(t for t in starts if t <= at), min(t for t in starts if t > at)


def observation_schedule(at: datetime, hours_jst: tuple[int, ...]) -> tuple[datetime, datetime]:
    """After the final 18:00 cutoff, only finish an earlier job until midnight."""
    at = utc(at)
    if at < CANDIDATE_START:
        at = min(at, utc(OBSERVE_THROUGH))
    slot, following = schedule(at, hours_jst)
    if slot <= OBSERVE_THROUGH < following < CANDIDATE_START:
        following = utc(CANDIDATE_START)
    return slot, following


class Clock:
    def now(self) -> datetime:
        return datetime.now(UTC)

    def monotonic(self) -> float:
        return monotonic()


class FixtureClock(Clock):
    """Explicitly injected by the demo and tests only."""

    def __init__(self, at: datetime):
        self.at = utc(at)
        self.elapsed = 0.0

    def now(self) -> datetime:
        return self.at

    def monotonic(self) -> float:
        return self.elapsed

    def advance(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError("time cannot run backwards")
        self.at += timedelta(seconds=seconds)
        self.elapsed += seconds
