"""Owner-only run on cs.IR. Dates and inputs cannot be set by a web request.

The December schedule is closed in the worker entry point. START and STOP only
bound its records; rules carry no last day so that manual runs keep the latest ones.
"""

from datetime import date, datetime, time, timedelta

from pjt03.common.clock import JST, millis
from pjt03.common.rehearsal import policy_day

START = datetime(2026, 12, 16, tzinfo=JST)
LAST = datetime(2026, 12, 27, tzinfo=JST)
STOP = LAST + timedelta(days=1)
OPEN = time(16)
EMPTY_RECHECK = time(17)
# Leave the 18:00 slot to the independent cs.CL collector.
EDITORIAL = time(18, 3)
FIRST_RUN = datetime.combine(START.date(), OPEN, JST)
URL = "https://rss.arxiv.org/rss/cs.IR"
SOURCE_ID = "arxiv_cs_ir"
POLICY_ID = "arxiv-cs-ir-early-v1"


# Only newly granted owner drafts. The original due date and morning log stay immutable.
CARRY_FIRST = date(2026, 12, 20)
# Legacy grants and articles without a valid carry keep the original limit.
MAX_AGE = 72 * 3600 * 1000
WEEK_FIRST = date(2026, 12, 24)
WEEK_VERSION = "week-v1"


def freshness_hours(day: date) -> int:
    """Age budget selected by the original scheduled issue in Japan."""
    return 168 if policy_day(day) >= WEEK_FIRST else 72


def intake_age(day: date) -> int:
    return freshness_hours(day) * 3600_000


def discovery_start(day: date, *, timezone_margin=False) -> date:
    # A feed can express its publication date one day behind Japan.
    return day - timedelta(days=freshness_hours(day) // 24 + int(timezone_margin))


def publication_age(row, day: date) -> int:
    if row.get("freshness_version") == WEEK_VERSION and not is_fact_replay(row):
        due = date.fromisoformat(row["due"])
        if day == due or (day == due + timedelta(days=1) and _valid_carry(row, due)):
            return intake_age(due)
    return MAX_AGE


def is_fact_replay(row):
    """The signed source grant identifies reviewed facts even after evidence expiry."""
    return "replay_id" in row.get("release", {}).get("rights", {})


def carry_limit(day, purpose, until):
    """Return seconds like review_until. Require permission through the next purge."""
    if purpose != "early" or policy_day(day) < CARRY_FIRST:
        return None
    limit = millis(datetime.combine(day + timedelta(days=1), time(7, 15), JST))
    return limit // 1000 if until is None or limit < until else None


def carry_deadline(row):
    """Only READY evidence may survive the original purge. Do not extend legacy rows."""
    if (
        row.get("state") != "READY"
        or not row.get("carry_until")
        or is_fact_replay(row)
        or row.get("expired")
        or row.get("retired_hash")
        or not row.get("evidence", {}).get("facts")
    ):
        return None
    if _valid_carry(row, date.fromisoformat(row["due"])):
        return row["carry_until"]
    return None


def _valid_carry(row, day):
    """The same grant must survive approval and the purge of source text."""
    limit = row.get("carry_until")
    if not limit:
        return False
    rights = row.get("release", {}).get("rights")
    max_age = intake_age(day) if row.get("freshness_version") == WEEK_VERSION else MAX_AGE
    return not (
        limit != carry_limit(day, "early", None)
        or limit != row["review_until"] + 86400
        or (
            rights is not None
            and (rights.get("carry_until") != limit or rights["until"] <= limit * 1000)
        )
        or limit * 1000 > row["published_at"] + max_age
        or (row.get("deadline") and row["deadline"] <= limit * 1000)
    )


def evidence_end(row):
    return carry_deadline(row) or row.get("review_until", 0)


def opening(purpose: str) -> time:
    return OPEN if purpose == "early" else time(18)


def issue_date(local: datetime, purpose: str):
    return local.date() + timedelta(days=int(local.time() >= opening(purpose)))


def scheduled(at: datetime) -> bool:
    if at.hour == 7:
        return at.minute in (0, 5, 10, 15)
    if OPEN.hour <= at.hour < EDITORIAL.hour:
        return at.minute % 15 == 0
    return (at.hour < 7 or at.hour >= EDITORIAL.hour) and at.minute % 15 == EDITORIAL.minute
