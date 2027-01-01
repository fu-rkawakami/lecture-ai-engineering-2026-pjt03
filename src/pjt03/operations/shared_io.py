"""Supply dated source snapshots and an explicit model transport to the same daily job."""

from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from pjt03.adapters.feed_http import Reply
from pjt03.adapters.models import WireReply
from pjt03.common.clock import JST, utc
from pjt03.common.diagnostics import record_detail
from pjt03.common.rehearsal import SendRefused, rehearsal
from pjt03.editorial.selection import Hold

SEND_SECONDS = 130
SEND_MARGIN = timedelta(seconds=SEND_SECONDS + 60)  # Include settlement.


def _first(*ends: datetime | None) -> datetime:
    return min(utc(end) for end in ends if end is not None)


@dataclass(frozen=True, kw_only=True)
class Inputs:
    # Private operator inputs, never serialized. No pre-selected drafts or decisions.
    as_of: datetime
    until: datetime
    feeds: Mapping[str, Reply] = field(default_factory=dict)
    documents: Mapping[str, bytes] = field(default_factory=dict)
    # The callback must bound the entire operation (connection, request and
    # response) to 130 seconds, without retries.
    send: Callable | None = None
    send_until: datetime | None = None  # The owner's permission to send, for this batch only.
    verify_send: Callable[[], None] | None = None
    material_until: datetime | None = None
    retention_until: datetime | None = None


@dataclass
class Transport:
    store: object
    clock: object
    inputs: Inputs | None
    source_until: datetime | None = None

    @property
    def policy_day(self):
        return date.fromisoformat(self.store.run.marker["policy_day"])

    def material_deadline(self) -> datetime:
        return _first(self.inputs.until, self.inputs.material_until)

    def retention_deadline(self) -> datetime:
        return _first(self.material_deadline(), self.inputs.retention_until)

    def check(self):
        self.store.check()
        if self.inputs is not None and not (
            self.inputs.as_of.astimezone(JST).date() == self.clock.now().date()
            and utc(self.inputs.as_of) <= utc(self.clock.now())
            and utc(self.store.run.clock.now())
            < _first(self.inputs.until, self.inputs.retention_until)
        ):
            raise Hold("PERMISSION_CHANGED")

    def check_material(self):
        self.check()
        if self.inputs is not None and utc(self.store.run.clock.now()) >= self.material_deadline():
            raise Hold("PERMISSION_CHANGED")

    def check_send(self):
        self.check()
        if not self.inputs or not self.inputs.send or self.inputs.send_until is None:
            raise Hold("PERMISSION_DENIED")
        end = _first(self.retention_deadline(), self.inputs.send_until, self.source_until)
        if self.inputs.verify_send is not None:
            self.inputs.verify_send()
        self.store.check_openai_stops(self.clock.now())
        # Read the clock last. A reply and its settlement must both fit before the end.
        if utc(self.store.run.clock.now()) + SEND_MARGIN >= end:
            raise Hold("PERMISSION_CHANGED")

    def feed(self, source):
        self.check_material()
        if not self.inputs or source.feed_url not in self.inputs.feeds:
            record_detail("REHEARSAL_NO_INPUT")
            return Reply(503)
        return self.inputs.feeds[source.feed_url]

    def document(self, url):
        self.check_material()
        if not self.inputs or url not in self.inputs.documents:
            record_detail("REHEARSAL_NO_INPUT")
            return None
        return self.inputs.documents[url]

    def send(self, route, payload):
        from pjt03.run_control.costs import LUNA, SOL

        try:
            self.check_send()
            if route not in (LUNA, SOL):
                raise Hold("ROUTE_DENIED")
        except Exception as exc:
            raise SendRefused(
                exc.reason if isinstance(exc, Hold) else "PERMISSION_CHANGED"
            ) from None
        clock = self.store.run.clock
        started = clock.monotonic()
        wall_start = utc(clock.now())
        try:
            reply = self.inputs.send(route, payload)
        except SendRefused:
            # Once the callback starts, even this exception cannot prove non-delivery.
            raise Hold("OUTCOME_UNKNOWN") from None
        # The monotonic clock can pause during sleep, and wall time can move backwards.
        if clock.monotonic() - started > SEND_SECONDS or utc(clock.now()) - wall_start > timedelta(
            seconds=SEND_SECONDS
        ):
            raise Hold("OUTCOME_UNKNOWN")
        if not isinstance(reply, WireReply):
            raise Hold("INVALID_OUTPUT")
        return reply

    def probe(self, *, day=None, entry=None):
        from pjt03.operations.api import browse

        self.check()
        path = "news/" + entry if entry else "news"
        query = dict(since=day, through=day) if day else {}
        return browse(self.store, self.clock, "", "monitor", "GET", path, query, {})


@contextmanager
def isolated(store, clock, inputs):
    io = Transport(store, clock, inputs)
    io.check()
    token = rehearsal.set(io)
    try:
        yield
    finally:
        rehearsal.reset(token)
