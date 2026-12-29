"""Supply dated source snapshots and an explicit model transport to the same daily job."""

from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime

from pjt03.adapters.feed_http import Reply
from pjt03.adapters.models import WireReply
from pjt03.common.clock import JST, utc
from pjt03.common.diagnostics import record_detail
from pjt03.common.rehearsal import rehearsal
from pjt03.editorial.selection import Hold


@dataclass(frozen=True, kw_only=True)
class Inputs:
    # Private operator inputs, never serialized. No pre-selected drafts or decisions.
    as_of: datetime
    until: datetime
    feeds: Mapping[str, Reply] = field(default_factory=dict)
    documents: Mapping[str, bytes] = field(default_factory=dict)
    send: Callable | None = None


@dataclass
class Transport:
    store: object
    clock: object
    inputs: Inputs | None

    @property
    def policy_day(self):
        return date.fromisoformat(self.store.run.marker["policy_day"])

    def check(self):
        self.store.check()
        if self.inputs is not None:
            if not (
                self.inputs.as_of.astimezone(JST).date() == self.clock.now().date()
                and utc(self.inputs.as_of) <= self.clock.now()
                and self.store.run.clock.now() < utc(self.inputs.until)
                and self.inputs.until.timestamp() >= self.store.expires
            ):
                raise Hold("PERMISSION_CHANGED")

    def feed(self, source):
        self.check()
        if not self.inputs or source.feed_url not in self.inputs.feeds:
            record_detail("REHEARSAL_NO_INPUT")
            return Reply(503)
        return self.inputs.feeds[source.feed_url]

    def document(self, url):
        self.check()
        if not self.inputs or url not in self.inputs.documents:
            record_detail("REHEARSAL_NO_INPUT")
            return None
        return self.inputs.documents[url]

    def send(self, route, payload):
        self.check()
        if not self.inputs or not self.inputs.send:
            raise Hold("PERMISSION_DENIED")
        # Also guard tools such as Web search, which use their own transport wrapper.
        from pjt03.run_control.costs import LUNA, SOL

        if route not in (LUNA, SOL):
            raise Hold("ROUTE_DENIED")
        reply = self.inputs.send(route, payload)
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
