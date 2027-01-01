"""Supply dated source snapshots and an explicit model transport to the same daily job."""

from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from pjt03.adapters.feed_http import Reply
from pjt03.adapters.models import WireReply
from pjt03.common.clock import EPOCH, JST, utc
from pjt03.common.diagnostics import record_detail
from pjt03.common.rehearsal import SendRefused, rehearsal
from pjt03.editorial.selection import Hold

SEND_SECONDS = 130
SEND_MARGIN = timedelta(seconds=SEND_SECONDS + 60)  # Include settlement.


@dataclass(frozen=True, kw_only=True)
class Inputs:
    # Private operator inputs, never serialized. No pre-selected drafts or decisions.
    as_of: datetime
    until: datetime
    feeds: Mapping[str, Reply] = field(default_factory=dict)
    documents: Mapping[str, bytes] = field(default_factory=dict)
    # Extended owner Window: the callback must bound the entire operation
    # (connection, request and response) to 130 seconds, without retries.
    send: Callable | None = None
    material_until: datetime | None = None
    send_until: datetime | None = None
    retention_until: datetime | None = None
    # Operator attestation for a fresh batch, never inferred from an existing cache.
    newly_authorized: bool = False


@dataclass
class Transport:
    store: object
    clock: object
    inputs: Inputs | None
    source_until: datetime | None = None
    order: object = None

    @property
    def policy_day(self):
        return date.fromisoformat(self.store.run.marker["policy_day"])

    def _session_deadline(self) -> datetime:
        session_until = getattr(self.store, "session_until", None)
        if session_until is not None:
            return utc(session_until)
        return datetime.fromtimestamp(self.store.expires, UTC)

    def _min_deadline(self, *extras: datetime | None) -> datetime:
        limits = [self._session_deadline()]
        if self.inputs is not None:
            limits.append(utc(self.inputs.until))
            for item in extras:
                if item is not None:
                    limits.append(utc(item))
        return min(limits)

    def material_deadline(self) -> datetime:
        return self._min_deadline(self.inputs.material_until if self.inputs is not None else None)

    def new_material_deadline(self) -> datetime:
        from pjt03.operations.owner_window import owner_send_deadline
        from pjt03.operations.shared_run import Scoped

        if (
            not isinstance(self.store, Scoped)
            or not self.inputs
            or self.inputs.newly_authorized is not True
            or self.inputs.material_until is None
            or self.inputs.retention_until is None
        ):
            raise Hold("PERMISSION_CHANGED")
        return min(owner_send_deadline(self.store.run), self.retention_deadline())

    def send_deadline(self) -> datetime:
        limits = [self._session_deadline()]
        if self.source_until is not None:
            limits.append(self.source_until)
        permit = getattr(getattr(self.store, "run", None), "permit", None)
        if permit is not None:
            end = EPOCH + timedelta(milliseconds=permit.until)
            if (
                self.inputs is not None
                and self.inputs.send_until is not None
                and utc(self.store.run.clock.now()) >= end
            ):
                end = self.new_material_deadline()
            limits.append(end)
        if self.inputs is not None:
            limits.append(utc(self.inputs.until))
            if self.inputs.send_until is not None:
                limits.append(utc(self.inputs.send_until))
        return min(limits)

    def retention_deadline(self) -> datetime:
        if self.inputs is None:
            return self._session_deadline()
        return self._min_deadline(self.inputs.retention_until, self.inputs.material_until)

    def check(self):
        self.store.check()
        if self.inputs is not None:
            now_utc = utc(self.store.run.clock.now())
            if self.inputs.material_until is not None:
                utc(self.inputs.material_until)
            if self.inputs.send_until is not None:
                utc(self.inputs.send_until)
            if not (
                self.inputs.as_of.astimezone(JST).date() == self.clock.now().date()
                and utc(self.inputs.as_of) <= utc(self.clock.now())
                and now_utc < utc(self.inputs.until)
                and (
                    self.inputs.retention_until is None
                    or now_utc < utc(self.inputs.retention_until)
                )
            ):
                raise Hold("PERMISSION_CHANGED")

    def check_material(self):
        self.check()
        if self.inputs is not None and utc(self.store.run.clock.now()) >= self.material_deadline():
            raise Hold("PERMISSION_CHANGED")

    def extended_owner(self):
        from pjt03.daily.policy import OWNER_STOP
        from pjt03.operations.owner_window import window

        return window(self.store) is not None and utc(self.store.run.clock.now()) >= utc(OWNER_STOP)

    def check_send(self, *, sending=False):
        from pjt03.operations.owner_window import check_owner_continuity

        self.check()
        end = self.send_deadline()
        extended = self.extended_owner()
        now = utc(self.store.run.clock.now())
        if not extended and "period" in getattr(self.store.run, "marker", {}):
            raise Hold("PERMISSION_CHANGED")
        if now >= end or extended and now + SEND_MARGIN >= end:
            raise Hold("PERMISSION_CHANGED")
        if extended:
            self.store.check_openai_stops(self.clock.now())
            if "period" in self.store.run.marker:
                from .period_budget import check

                check(self, sending=sending)
            else:
                check_owner_continuity(self.store, now)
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

    def _check_route(self, route):
        self.check_send(sending=True)
        if not self.inputs or not self.inputs.send:
            raise Hold("PERMISSION_DENIED")
        # Also guard tools such as Web search, which use their own transport wrapper.
        from pjt03.run_control.costs import LUNA, SOL

        if route not in (LUNA, SOL):
            raise Hold("ROUTE_DENIED")
        if self.order is not None:
            if self.order.route != route:
                raise Hold("ROUTE_DENIED")
            self.order.sent = True

    def send(self, route, payload):
        try:
            self._check_route(route)
        except Exception as exc:
            if not self.extended_owner():
                raise
            raise SendRefused(
                exc.reason if isinstance(exc, Hold) else "PERMISSION_CHANGED"
            ) from None

        clock = self.store.run.clock
        if extended := self.extended_owner():
            started = clock.monotonic()
            wall_start = utc(clock.now())
        try:
            reply = self.inputs.send(route, payload)
        except SendRefused:
            # Once the callback starts, even this exception cannot prove non-delivery.
            raise Hold("OUTCOME_UNKNOWN") from None
        # The monotonic clock can pause during sleep, and wall time can move backwards.
        if extended and (
            clock.monotonic() - started > SEND_SECONDS
            or utc(clock.now()) - wall_start > timedelta(seconds=SEND_SECONDS)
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
