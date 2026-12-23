"""Retrospective source-supply estimate, with no network, AWS or model calls.

Use this offline in a single process. Both scenarios start with no prior articles,
use the same 168-hour window and compare the same frozen inputs. The first day
therefore includes a backlog. The estimate cannot establish historical feed arrival,
rights, actual budget availability or approval rates. Never log the second return value.
"""

from collections import Counter
from datetime import date, timedelta
from unittest.mock import patch

from pjt03.daily import early
from pjt03.daily.desk import minute
from pjt03.discovery import bulletins as feeds
from pjt03.discovery import cloud_notes
from pjt03.discovery.types import Invalid
from pjt03.evaluation import require
from pjt03.operations import bulletin_updates as updates
from pjt03.operations.release_identity import note_id

FIRST = date(2026, 12, 17)
DEDICATED_LIMIT = 10


def _collect(cloud, groups, failed, target):
    days, additions = [], {}
    seen, products = set(), set()
    for i in range(7):
        day = FIRST + timedelta(days=i)
        key = day.isoformat()
        now = minute(day - timedelta(days=1), 18, 3)
        errors = list(failed)
        try:
            notes, _ = cloud_notes.screen(
                cloud, day, now, include_heading=True, include_claude=True
            )
        except Invalid:
            errors.append("cloud")
            notes = ()
        new = {}
        for note in notes:
            iso = note.when.date().isoformat()
            identity = note_id(note.product, note.release, iso)
            if identity not in seen:
                new[identity] = (iso, note.product)
        if len(new) > DEDICATED_LIMIT:
            # cloud_updates.collect rejects the entire batch in this case.
            errors.append("cloud_limit")
            new.clear()
        seen.update(new)
        products.update(new.values())
        batches = {name: feeds.fresh(rows, day, now) for name, rows in groups.items()}
        if "gcp" in batches:
            batches["gcp"] = [r for r in batches["gcp"] if not updates.cloud_overlap(r, products)]
        picked = updates.shortlist(batches, seen.__contains__, limit=max(0, target - len(new)))
        seen.update(feeds.identity(r) for _, r in picked)
        additions[key] = picked
        counts = Counter(name for name, _ in picked)
        days.append(
            dict(
                day=key,
                before=len(new),
                after=len(new) + len(picked),
                added=len(picked),
                by_feed={"cloud": len(new), **{n: counts[n] for n in feeds.FEEDS}},
                errors=errors,
            )
        )
    totals = {metric: sum(d[metric] for d in days) for metric in ("before", "after", "added")}
    summary = dict(
        days=days,
        **totals,
        before_mean=totals["before"] / len(days),
        after_mean=totals["after"] / len(days),
        days_with_errors=sum(bool(d["errors"]) for d in days),
    )
    return summary, additions


def replay(*, cloud: bytes, data: dict[str, bytes], target=updates.DAILY_TARGET):
    """Return publishable counts and separate in-memory (feed name, row) additions by day."""
    require(
        type(target) is int
        and 1 <= target <= DEDICATED_LIMIT
        and type(cloud) is bytes
        and type(data) is dict
        and set(data) == set(feeds.FEEDS)
        and all(type(v) is bytes for v in data.values())
    )
    groups, failed = {}, []
    for name in feeds.FEEDS:
        try:
            groups[name] = feeds.read(name, data[name])
        except Invalid:
            failed.append(name)
    with patch.object(early, "WEEK_FIRST", FIRST):
        return _collect(cloud, groups, failed, target)
