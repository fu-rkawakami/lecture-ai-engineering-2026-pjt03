"""One fenced morning publication per edition, independent of the three wake-up slots."""

from dataclasses import replace
from time import sleep
from uuid import uuid4

from pjt03.adapters.dynamo import Conflict
from pjt03.common.clock import millis
from pjt03.daily.jobs import tick

WORK_S = 90
RESERVE_MS = 30_000
LEASE_MS = 180_000


class Interrupted(Exception):
    """Stop without certifying a late probe or counting it as a network failure."""


class MorningRun:
    """Restrict the publication desk to reads and writes fenced by this day's lease."""

    def __init__(self, store, clock, start, began, context):
        self.store = store
        self.settings, self.table = store.settings, store.table
        self.clock = clock
        self.began = began
        self.context = context
        self.cutoff = millis(start.replace(hour=7, minute=15, second=0, microsecond=0))
        self.last_slot = start.minute >= 10
        self.key = "RUN#MORNING#" + start.date().isoformat()

    def _check(self, reserve_ms=0):
        now = millis(self.clock.now())
        if now >= self.row["lease_until"]:
            raise Interrupted("LEASE_LOST")
        self._budget(now, reserve_ms)
        return now

    def _budget(self, now, reserve_ms):
        if (
            now + reserve_ms >= self.cutoff
            or (self.clock.monotonic() - self.began) * 1000 + reserve_ms >= WORK_S * 1000
            or self.context is not None
            and self.context.get_remaining_time_in_millis() <= RESERVE_MS + reserve_ms
        ):
            raise Interrupted("TIME_SLICE")

    def acquire(self, grant):
        row = self.store.get("SCHEDULED", self.key)
        now = millis(self.clock.now())
        remaining = row.get("lease_until", 0) - now
        if self.last_slot and 0 < remaining <= 60_000:
            # A delayed 07:05 invocation can leave a lease past 07:10. It must
            # expire before takeover. Keep time for index, search and details.
            self._budget(now, remaining + 24_000)
            sleep(remaining / 1000)
            row = self.store.get("SCHEDULED", self.key)
            now = millis(self.clock.now())
        if row.get("lease_until", 0) > now:
            raise Interrupted("LEASE_BUSY")
        row.update(
            pk="SCHEDULED",
            sk=self.key,
            owner=uuid4().hex,
            lease_until=now + LEASE_MS,
            state="RUNNING",
            started=now,
        )
        try:
            self.store.commit(row, active_grant=grant)
        except Conflict:
            raise Interrupted("LEASE_BUSY") from None
        self.row = row

    def release(self, state):
        now = millis(self.clock.now())
        if now >= self.row["lease_until"]:
            raise Interrupted("LEASE_LOST")
        done = dict(self.row, state=state, lease_until=0)
        del done["owner"]
        try:
            self.store.commit(done, guard=(self.row["owner"], now))
        except Conflict:
            raise Interrupted("LEASE_LOST") from None
        self.row = done

    def before_probe(self):
        self._check()
        live = self.store.get("SCHEDULED", self.key)
        if live.get("owner") != self.row["owner"] or live.get("revision") != self.row["revision"]:
            raise Interrupted("LEASE_LOST")
        self._check(reserve_ms=4_000)

    def get(self, pk, sk):
        self._check()
        return self.store.get(pk, sk)

    def query(self, pk, prefix):
        self._check()
        for item in self.store.query(pk, prefix):
            self._check()
            yield item

    def commit(self, *rows, active_grant, setup_revision=None):
        now = self._check()
        self.store.commit(
            self.row,
            *rows,
            guard=(self.row["owner"], now),
            active_grant=active_grant,
            setup_revision=setup_revision,
        )


def publish(store, clock, permit, start, began, context):
    run = MorningRun(store, clock, start, began, context)
    try:
        run.acquire(permit.grant)
        result = dict(state="FAILED")
        try:
            result = tick(run, clock, replace(permit, store=run), scheduled_start=start)
        except Interrupted as exc:
            result = dict(state=str(exc))
        finally:
            run.release(result["state"])
        return result
    except Interrupted as exc:
        return dict(state=str(exc))
