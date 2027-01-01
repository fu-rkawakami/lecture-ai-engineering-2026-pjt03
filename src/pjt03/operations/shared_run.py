"""The manual run's ledger and clock. Business decisions stay with the daily worker."""

from datetime import date, datetime, timedelta

from pjt03.adapters.dynamo import Store, pack
from pjt03.common.clock import JST, Clock, millis, utc
from pjt03.common.config import Hold, digest, encoded
from pjt03.common.rehearsal import RETENTION, rehearsal
from pjt03.daily import early
from pjt03.daily.desk import minute
from pjt03.operations import runtime
from pjt03.operations.manual import plain, rules
from pjt03.operations.owner_window import CURRENT, Window, same_revision, without_end
from pjt03.reader.contract import ApiError

# Costs, stops, attempts and settings carry no source text. They are never forgotten.
_RECORDS = frozenset(
    {
        "SETUP",
        "CONTROL",
        "STATS",
        "NIGHT",
        "ISSUE",
        "MONITOR",
        "SCHEDULED",
        "SOURCES",
        "WEB_CHECK",
        "PROBE_STOP",
        "PROBE_PENDING",
        "RESOLUTION",
        "DISCOVERY_STOP",
        "DISCOVERY_CURSOR",
        "PRIMARY_CURSOR",
    }
)


def _kind(pk, sk):
    """Anything not listed may hold source text or a reason, and lasts 30 days at most."""
    if pk == "OP" or (pk == "STATS" and sk.startswith("INTEREST#")):
        return "timed"
    if (
        pk in _RECORDS
        or pk.startswith(("PROBE#", "PROBE_DAY#"))
        or (pk.startswith("INBOX#") and sk == "STATE")
    ):
        return "record"
    return "material"


class BusinessClock(Clock):
    def __init__(self, at):
        self.at = at

    def now(self):
        return self.at


def start(store, clock, owner, *, day=None, replace=None):
    """Point the fixed row at a prepared run. It begins stopped, with nothing of the last run.

    `replace` is the revision of the row being replaced, whose run must be stopped already.
    """
    if not isinstance(store, Window) or not owner:
        raise ApiError(403, "FORBIDDEN")
    now = clock.now()
    today = now.astimezone(JST).date()
    day = day or today
    prior = store.get(*CURRENT)
    setup = store.get("SETUP", "READY")
    control = store.get("CONTROL", "PERMISSION")
    permit = runtime.permit_for(store, control.get("data"))
    if (
        replace != prior.get("revision")
        or store.run_id == prior.get("run_id")
        or setup.get("grant") != permit.grant
        or "paused" in setup
        or "revoked" in setup
        or not early.FIRST_RUN.date() <= day <= today
    ):
        raise ApiError(409, "UNAVAILABLE")
    checks = ()
    if prior:
        old = Window(plain(store), prior["run_id"])
        last = old.get("SETUP", "READY")
        if "paused" not in last:
            raise ApiError(409, "UNAVAILABLE")
        old_base = plain(store)
        # Store.query uses ConsistentRead=True. Never replace a run with unresolved sends.
        if any(row.get("active") for row in old_base.query(old.prefix + "PROBE_PENDING", "")):
            raise ApiError(409, "UNAVAILABLE")
        stops = {row["sk"]: row for row in old_base.query(old.prefix + "PROBE_STOP", "")}
        if any(row.get("stopped") for row in stops.values()):
            raise ApiError(409, "UNAVAILABLE")
        checks = [same_revision(old, ("SETUP", "READY"), last["revision"])]
        for sk in ("openai", "google", "web_search", "dev_openai", "dev_google", "dev_web_search"):
            if sk in stops:
                checks.append(
                    same_revision(old_base, (old.prefix + "PROBE_STOP", sk), stops[sk]["revision"])
                )
            else:
                checks.append(
                    dict(
                        ConditionCheck=dict(
                            TableName=old_base.table,
                            Key=pack(dict(pk=old.prefix + "PROBE_STOP", sk=sk)),
                            ConditionExpression="attribute_not_exists(pk)",
                        )
                    )
                )
    marker = dict(
        pk=CURRENT[0],
        sk=CURRENT[1],
        owner=digest(encoded(owner)),
        run_id=store.run_id,
        grant=permit.grant,
        first_day=str(day),
        day=str(day),
        shared_daily=True,
        policy_day=str(today + timedelta(days=1)),
        as_of_ms=millis(now),
        manual_now=minute(day, 0).isoformat(),
        rules=digest(encoded(rules(setup))),
        revision=replace or 0,
    )
    store.commit(
        marker,
        dict(setup, paused=True),
        dict(rules(setup), pk=store.prefix + "SETUP", primary_approvals=[]),
        dict(pk=store.prefix + "CONTROL", sk="PERMISSION", data=control["data"]),
        extra_checks=checks,
    )


class Scoped(Store):
    expiry_field = "sim_expires"
    review_limit = 20
    publish_all_approved = True

    def __init__(self, run):
        super().__init__(run.base.client, run.base.settings)
        self.run = run
        self.prefix = run.base.prefix
        self._ends: dict[tuple[str, str], int] = {}
        self._expired: dict[tuple[str, str], int] = {}
        self._source_ends: dict[str, int] = {}

    def bound_end(self, event_id: str, end: int) -> None:
        if type(end) is int:
            prior = self._source_ends.get(event_id)
            self._source_ends[event_id] = end if prior is None else min(prior, end)

    def source_end(self, event_id: str | None) -> int | None:
        return None if event_id is None else self._source_ends.get(event_id)

    def partition(self, pk):
        # The day's spending is one row for every run, so starting over never resets the limit.
        return ("" if pk.startswith("PROBE_DAY#") else self.prefix) + super().partition(pk)

    def check(self):
        self.run.check()

    def _early_expiry(self):
        return None  # The December limit never applies here. commit() sets every end.

    def _extra_checks(self):
        setup = self.run.check()
        return [
            same_revision(self.run.base, CURRENT, self.run.marker["revision"]),
            same_revision(self.run.base, ("SETUP", "READY"), setup["revision"]),
        ]

    def _logical(self, row):
        """AWS TTL deletes late. Hide a text from the moment it ends, in real time."""
        if not row:
            return {}
        key = row["pk"], row["sk"]
        end = row.pop("expires_at", None)
        if _kind(*key) != "record":
            if type(end) is not int:
                return {}  # A text without an end is unusable, and nothing may replace it.
            if self.run.clock.now().timestamp() >= end:
                self._expired[key] = row["revision"]
                return {}
            self._ends[key] = end
        self._expired.pop(key, None)
        if self.expiry_field in row:
            row["expires_at"] = row.pop(self.expiry_field)
        return row

    def get(self, pk, sk):
        return without_end(pk, sk, self._logical(super().get(pk, sk)))

    def query(self, pk, prefix):
        for row in super().query(pk, prefix):
            if logical := self._logical(row):
                yield logical

    def recent_days(self, pk, latest, count):
        for row in super().recent_days(pk, latest, count):
            if logical := self._logical(row):
                yield logical

    def check_openai_stops(self, at):
        for scope in ("openai", "dev_openai"):
            stop = self.get("PROBE_STOP", scope)
            if stop.get("stopped"):
                reason = stop.get("reason") if scope == "openai" else None
                known = reason in ("AUTH_BLOCKED", "BILLING_BLOCKED", "COST_OVERRUN")
                raise Hold(reason if known else "ROUTE_BLOCKED")
            if stop.get("retry_at", 0) > millis(at):
                raise Hold("RETRY_BLOCKED")

    def _material_end(self, row, now, limit):
        """The first of 30 days, the inputs, the article's rights and every earlier end."""
        key = row["pk"], row["sk"]
        ends = [int((now + RETENTION).timestamp())]
        if limit is not None:
            ends.append(int(limit.timestamp()))
        if row.get("revision", 0):
            if key not in self._ends:
                self.get(*key)
            if key not in self._ends:
                raise Hold("PERMISSION_CHANGED")
            ends.append(self._ends[key])
        if "retention_until" in row:
            ends.append(row["retention_until"])
        if row["pk"] in ("NEWS", "REVIEW") and row["sk"] in self._source_ends:
            ends.append(self._source_ends[row["sk"]])
        if rights := row.get("release", {}).get("rights"):
            ends.append(rights["until"] // 1000)
        end = min(ends)
        if type(end) is not int or now.timestamp() >= end:
            raise Hold("PERMISSION_CHANGED")
        return end

    def commit(self, *rows, **conditions):
        now = utc(self.run.clock.now())
        io = rehearsal.get()
        limit = None
        if io is not None and io.store is self and io.inputs is not None:
            io.check()
            limit = io.retention_deadline()
        physical = []
        for row in rows:
            key = row["pk"], row["sk"]
            kind = _kind(*key)
            saved = {k: v for k, v in row.items() if k != "expires_at"}
            if "expires_at" in row:
                # The worker's own expiry follows the simulated clock. AWS reads the real one.
                saved[self.expiry_field] = row["expires_at"]
            if kind == "timed":
                saved["expires_at"] = row["expires_at"]
            elif kind == "material":
                end = self._material_end(row, now, limit)
                saved.update(expires_at=end, retention_until=end)
            if not row.get("revision") and key in self._expired:
                saved["revision"] = self._expired[key]
            physical.append(saved)
        super().commit(*physical, **conditions)
        for row, saved in zip(rows, physical, strict=True):
            row["revision"] = saved["revision"]
            key = row["pk"], row["sk"]
            self._expired.pop(key, None)
            if "expires_at" in saved:
                self._ends[key] = saved["expires_at"]
            if "retention_until" in saved:
                row["retention_until"] = saved["retention_until"]


def session(run):
    run.check()
    at = utc(datetime.fromisoformat(run.marker["manual_now"])).astimezone(JST)
    if at.date() != run.day:
        raise ApiError(409, "UNAVAILABLE")
    store = Scoped(run)
    return store, BusinessClock(at), runtime.active(store, at)


def _save(run, at):
    setup = run.check()
    run.base.commit(
        dict(run.marker, day=str(at.date()), manual_now=at.isoformat()),
        active_grant=run.permit.grant,
        setup_revision=setup["revision"],
    )


def move(run, at):
    _, clock, _ = session(run)
    at = utc(at).astimezone(JST)
    if at.date() != run.day or at < clock.now() or at.second or at.microsecond:
        raise ApiError(409, "UNAVAILABLE")
    if at != clock.now():
        _save(run, at)


def _dispatch(store, clock, inputs):
    from pjt03.operations import worker
    from pjt03.operations.shared_io import isolated

    with isolated(store, clock, inputs):
        return worker.execute(store, clock, dict(scheduled_at=clock.now().isoformat()), lane="job")


def execute(run, *, inputs=None):
    store, clock, _ = session(run)
    return _dispatch(store, clock, inputs)


def advance(run, target: date):
    """Offline only. Publish the morning of a later day, then move the run there."""
    store, clock, _ = session(run)
    if target <= run.day:
        raise ApiError(409, "UNAVAILABLE")
    clock.at = minute(target, 7)
    result = _dispatch(store, clock, None)
    issue = store.get("ISSUE", str(target))
    if (
        not issue
        or issue.get("grant") != run.permit.grant
        or result["state"] in ("FAILED", "CONFLICT")
    ):
        raise ApiError(409, "UNAVAILABLE")
    _save(run, clock.now())
    return result
