"""The scheduling boundary accepts only a timestamp; callers inject trusted dependencies."""

from datetime import datetime

from pjt03.collection.collector import Collector
from pjt03.common.clock import utc
from pjt03.common.config import Source


def dispatch(event: object, service: Collector, sources: tuple[Source, ...]) -> dict:
    try:
        if not isinstance(event, dict) or set(event) != {"scheduled_at"}:
            raise ValueError
        value = event["scheduled_at"]
        if not isinstance(value, str):
            raise ValueError
        at = utc(datetime.fromisoformat(value))
        if at.minute % 15 or at.second or at.microsecond:
            raise ValueError
    except TypeError, ValueError, OverflowError:
        return {"status": "FAILED", "reason": "INVALID_EVENT", "results": []}

    started = service.clock.monotonic()
    results = []
    for source in sources:
        try:
            result = service.collect(source, at, invocation_start=started).public()
        except Exception:
            # Neither log nor re-raise exception text: it may contain RSS or credentials.
            # A CALLING job will be reconciled after lease expiry.
            result = {"source_id": source.source_id, "status": "FAILED", "reason": "UNEXPECTED"}
        results.append(result)
    due = [row for row in results if row["reason"] != "NO_DUE_SLOT"]
    if not due:
        return {"status": "SKIPPED", "reason": "NO_DUE_SLOT", "results": results}
    return {
        "status": "DONE" if all(row["status"] == "DONE" for row in due) else "INCOMPLETE",
        "results": results,
    }
