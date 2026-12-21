"""Opt-in historical short-article experiment. Never used by scheduled jobs."""

from dataclasses import asdict

from pjt03.common.config import Hold
from pjt03.run_control.costs import HELIUM

INPUT_CAP = 8192
BASE_OUTPUT = 8192
OUTPUT_STEPS = tuple(BASE_OUTPUT * n for n in range(2, 6))


def exhausted(ticket, *, cap, event_id, request_hash):
    """Require a matching, fully billed, empty generation before changing the cap."""
    if not isinstance(ticket, dict) or type(cap) is not int or cap not in OUTPUT_STEPS:
        return False
    usage = ticket.get("usage")
    if not isinstance(usage, dict) or type(usage.get("inputs")) is not int:
        return False
    if not 0 <= usage["inputs"] <= INPUT_CAP:
        return False
    return (
        bool(event_id and request_hash)
        and ticket.get("event_id") == event_id
        and ticket.get("request_hash") == request_hash
        and ticket.get("simulated") is False
        and ticket.get("stage") == "article"
        and ticket.get("route") == asdict(HELIUM)
        and ticket.get("status") == "SETTLED"
        and ticket.get("outcome") == "DONE"
        and not ticket.get("reason")
        and ticket.get("output_hash") == ""
        and ticket.get("max_output") == cap
        and ticket.get("reserved_micro_usd") == HELIUM.micros(INPUT_CAP, cap)
        and ticket.get("actual_micro_usd") == HELIUM.micros(usage["inputs"], cap)
        and all(type(n) is int for n in usage.values())
        and usage
        == dict(inputs=usage["inputs"], visible=0, thinking=cap, cache_read=0, cache_write=0)
    )


def probe_article(send, receipt, *, event_id, ceiling):
    """A single authorized experiment. Callers isolate tickets and keep one global budget.

    Bind the input and charge each cap once in send. receipt returns the settled
    ticket and the independently computed request fingerprint for that cap.
    """
    if type(ceiling) is not int or ceiling not in OUTPUT_STEPS or not event_id:
        raise Hold("PURPOSE_DENIED")
    for cap in OUTPUT_STEPS:
        try:
            return send(cap)
        except Hold as exc:
            if exc.reason != "ARTICLE_OUTPUT_LIMIT" or cap == ceiling:
                raise
            row, expected = receipt(cap)
            if not exhausted(row, cap=cap, event_id=event_id, request_hash=expected):
                raise Hold("UNVERIFIED_LIMIT") from exc
    raise Hold("ARTICLE_OUTPUT_LIMIT")
