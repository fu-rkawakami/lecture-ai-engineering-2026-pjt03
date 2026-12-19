"""Separate owner-only run. Dates and inputs cannot be set by a web request."""

from datetime import datetime, time, timedelta

from pjt03.common.clock import JST

START = datetime(2026, 12, 16, tzinfo=JST)
LAST = datetime(2026, 12, 27, tzinfo=JST)
STOP = datetime(2026, 12, 28, tzinfo=JST)
OPEN = time(16)
EMPTY_RECHECK = time(17)
# Leave the 18:00 slot to the independent cs.CL collector.
EDITORIAL = time(18, 3)
FIRST_RUN = datetime.combine(START.date(), OPEN, JST)
END_RUN = datetime.combine(LAST.date(), OPEN, JST)
URL = "https://rss.arxiv.org/rss/cs.IR"
SOURCE_ID = "arxiv_cs_ir"
POLICY_ID = "arxiv-cs-ir-early-v1"


def opening(purpose: str) -> time:
    return OPEN if purpose == "early" else time(18)


def issue_date(local: datetime, purpose: str):
    return local.date() + timedelta(days=int(local.time() >= opening(purpose)))


def scheduled(at: datetime) -> bool:
    if not FIRST_RUN <= at < STOP:
        return False
    if at.hour == 7:
        return at.minute in (0, 5, 10, 15)
    if OPEN.hour <= at.hour < EDITORIAL.hour:
        return at.minute % 15 == 0
    return (at.hour < 7 or at.hour >= EDITORIAL.hour) and at.minute % 15 == EDITORIAL.minute
