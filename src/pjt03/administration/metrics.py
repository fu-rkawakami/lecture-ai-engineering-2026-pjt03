"""A04: count each canonical event once per contributing feed for a fixed cohort."""

from collections.abc import Iterable
from datetime import datetime

from pjt03.delivery.edition import Book
from pjt03.editorial.workflow import Report


def measure(reports: Iterable[Report], book: Book, now: datetime) -> dict[str, dict[str, int]]:
    """Input is chronological, with corrections last. Counts are not additive across feeds."""
    live = {
        (s.source.source_id, book.canonical(item.event_id))
        for item in book.find(now)
        for s in item.review.report.event.stories
    }
    decisions = {}
    for report in reports:
        for story in report.event.stories:
            key = story.source.source_id, book.canonical(report.event.event_id)
            decisions[key] = report
    results = {}
    for key, report in decisions.items():
        row = results.setdefault(key[0], dict(candidates=0, judged=0, related=0, adopted=0, held=0))
        row["candidates"] += 1
        row["held"] += int(report.status == "HELD")
        if report.selection is not None:
            row["judged"] += 1
            row["related"] += int(report.selection.included)
        row["adopted"] += int(key in live)
    return results
