"""Per-invocation transports. Never configured by an HTTP body or a schedule."""

from contextvars import ContextVar
from datetime import timedelta

from pjt03.common.clock import JST, earliest, millis
from pjt03.common.config import Hold

# Source texts without a shorter limit. Measured from creation, in real time.
RETENTION = timedelta(days=30)

rehearsal = ContextVar("rehearsal", default=None)


class SendRefused(Hold):
    """Only Transport.send may signal that its callback has not started."""


def policy_day(day):
    """Use today's deployed rules with yesterday's sources, never change event timestamps."""
    io = rehearsal.get()
    return io.policy_day if io and day is not None else day


def material_end(*ends):
    """Milliseconds. A manual run never closes, so each source text needs its own end."""
    io = rehearsal.get()
    return earliest(*ends, millis(io.store.run.clock.now() + RETENTION) if io else None)


def grant_time(cutoff):
    io = rehearsal.get()
    return io.store.run.marker["as_of_ms"] if io else cutoff


def review_date(today):
    io = rehearsal.get()
    if not io:
        return today
    return io.store.run.clock.now().astimezone(JST).date()


def bind_source_end(event_id, end):
    """Record a source row's real-time retention end (epoch seconds) on the active manual store."""
    io = rehearsal.get()
    if io is not None and type(end) is int:
        io.store.bound_end(event_id, end)


def source_end(event_id):
    """Return the shortest real-time retention end recorded for this event, or None."""
    io = rehearsal.get()
    return io.store.source_end(event_id) if io is not None else None
