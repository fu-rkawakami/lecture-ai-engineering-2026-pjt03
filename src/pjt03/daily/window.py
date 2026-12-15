"""Publication bounds, request deadline and resume cutoff for one RSS run."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from pjt03.common.clock import CANDIDATE_END, CANDIDATE_START, JST, millis, utc
from pjt03.daily import early
from pjt03.daily.harvest import DAILY_START, EARLY_CUTOFF, EARLY_OPEN, EXTENDED_END, HarvestError

DAY = timedelta(days=1)


@dataclass(frozen=True, slots=True)
class CollectionWindow:
    local: datetime
    day: str
    start: datetime
    end: datetime
    deadline_ms: int
    expires_ms: int | None
    resume_only: bool


def collection_window(now: datetime, purpose: str, extended: bool) -> CollectionWindow:
    """Only the final candidate snapshot may start a new fetch after midnight."""
    if purpose not in ("candidate", "daily", "rehearsal", "early"):
        raise HarvestError("PURPOSE_DENIED", block=True)
    if type(extended) is not bool or (extended and purpose != "candidate"):
        raise HarvestError("PURPOSE_DENIED", block=True)
    try:
        local = utc(now).astimezone(JST)
    except ValueError, AttributeError, TypeError:
        raise HarvestError("PURPOSE_DENIED", block=True) from None

    slot = local.replace(hour=18, minute=0, second=0, microsecond=0)
    overnight = local < slot
    if overnight:
        slot -= DAY
    midnight = slot.replace(hour=0) + DAY
    if purpose == "candidate":
        end = EXTENDED_END if extended else CANDIDATE_END
        # Closing retries keep the publication range half-open at the original cutoff.
        if end <= local < end + timedelta(hours=1):
            return CollectionWindow(
                local=local,
                day="CLOSE#" + end.date().isoformat(),
                start=CANDIDATE_START,
                end=end,
                deadline_ms=millis(end + timedelta(hours=1)),
                expires_ms=None,
                resume_only=False,
            )
        if overnight or not CANDIDATE_START <= slot < end:
            raise HarvestError("WINDOW_CLOSED")
        start = CANDIDATE_START
        expires_ms = None
    elif purpose == "early":
        # Never issue a new GET after midnight. A finished snapshot can still
        # supply the remaining model stages until the operator cutoff.
        expiry = datetime.combine(midnight.date(), EARLY_CUTOFF, JST)
        if not (
            early.START <= slot < early.LAST
            and datetime.combine(slot.date(), EARLY_OPEN, JST) <= local < expiry
        ):
            raise HarvestError("WINDOW_CLOSED")
        start, end = max(early.START, slot - 7 * DAY), midnight
        expires_ms = millis(expiry)
    else:
        floor = DAILY_START if purpose == "daily" else EXTENDED_END + DAY
        expiry = midnight + timedelta(hours=7, minutes=15)
        if slot < floor or (purpose == "rehearsal" and slot >= DAILY_START) or local >= expiry:
            raise HarvestError("WINDOW_CLOSED")
        start, end = max(floor, slot - 7 * DAY), midnight
        expires_ms = millis(expiry)

    return CollectionWindow(
        local=local,
        day=slot.date().isoformat(),
        start=start,
        end=end,
        deadline_ms=millis(midnight),
        expires_ms=expires_ms,
        resume_only=overnight,
    )
