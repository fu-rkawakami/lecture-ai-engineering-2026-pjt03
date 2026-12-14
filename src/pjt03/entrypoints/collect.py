"""The scheduling boundary accepts only a timestamp; callers inject trusted dependencies."""

import json
import logging
from datetime import datetime

from pjt03.collection.collector import Collector
from pjt03.common.clock import utc
from pjt03.common.config import Source


def _diagnose(exc: Exception) -> None:
    # Only the last application frame, without paths, exception arguments or local data.
    location = {"module": __name__, "function": "dispatch", "line": 0}
    tb = exc.__traceback__
    while tb is not None:
        module = tb.tb_frame.f_globals.get("__name__", "")
        name = tb.tb_frame.f_code.co_name
        if (
            module.startswith("pjt03.")
            and all(part.isidentifier() for part in module.split("."))
            and name.isidentifier()
        ):
            location = dict(module=module, function=name, line=tb.tb_lineno)
        tb = tb.tb_next
    cls = type(exc)
    kind = (
        cls.__name__
        if cls.__module__.split(".")[0] in {"builtins", "pjt03", "botocore", "ssl", "socket"}
        and cls.__name__.isidentifier()
        else "Exception"
    )
    logging.getLogger(__name__).error(
        json.dumps(dict(reason="UNEXPECTED", error_type=kind, **location))
    )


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
        except Exception as exc:
            _diagnose(exc)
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
