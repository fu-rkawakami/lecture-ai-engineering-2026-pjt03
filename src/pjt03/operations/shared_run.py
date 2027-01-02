"""The manual run's ledger and clock. Business decisions stay with the daily worker."""

from copy import deepcopy
from datetime import date, datetime, timedelta

from pjt03.adapters.dynamo import Store, pack
from pjt03.common.clock import JST, Clock, closed, millis, utc
from pjt03.common.config import Hold, OperationsLedger, digest, encoded
from pjt03.common.rehearsal import RETENTION, rehearsal
from pjt03.daily import early
from pjt03.daily.approval import APPROVAL_REVISION
from pjt03.daily.desk import minute
from pjt03.daily.read_model import (
    MAX_ITEM_BYTES,
    allowed_read_pk,
    build_legacy_issues,
    ddb_item_size,
    is_source_stopped,
    read_kind,
    read_news_sk,
    read_pk,
    source_stop_write,
    stop_pk,
    validate_issue_row,
    validate_read_news_row,
    validate_stop_row,
)
from pjt03.operations import runtime
from pjt03.operations.manual import Run, current, plain, rules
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
    if read_kind(pk) == "NEWS":
        return "read_news"
    if (
        pk in _RECORDS
        or (pk, sk) == APPROVAL_REVISION
        or pk.startswith(("PROBE#", "PROBE_DAY#"))
        or (pk.startswith("INBOX#") and sk == "STATE")
        or read_kind(pk) in ("STOP", "ISSUE")
    ):
        return "record"
    return "material"


class BusinessClock(Clock):
    def __init__(self, at):
        self.at = at

    def now(self):
        return self.at


def _unresolved(base, ledger):
    """Whether any request is still being sent, is unsettled or has an unknown outcome."""
    # Store.query uses ConsistentRead=True.
    return any(row.get("active") for row in base.query(ledger.prefix + "PROBE_PENDING", ""))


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
        # Starting over would empty the pinned ledger, so it waits for a later change.
        or store.ledger_id is not None
        or "ledger_id" in prior
    ):
        raise ApiError(409, "UNAVAILABLE")
    checks = ()
    if prior:
        old = Window(plain(store), prior["run_id"])
        last = old.get("SETUP", "READY")
        if "paused" not in last:
            raise ApiError(409, "UNAVAILABLE")
        old_base = plain(store)
        if _unresolved(old_base, old):
            raise ApiError(409, "UNAVAILABLE")
        stops = {row["sk"]: row for row in old_base.query(old.prefix + "PROBE_STOP", "")}
        if any(row.get("stopped") for row in stops.values()):
            raise ApiError(409, "UNAVAILABLE")
        checks = [same_revision(old, ("SETUP", "READY"), last.get("revision"))]
        for sk in ("openai", "google", "web_search", "dev_openai", "dev_google", "dev_web_search"):
            key = old.prefix + "PROBE_STOP", sk
            if sk in stops:
                checks.append(same_revision(old_base, key, stops[sk].get("revision")))
            else:
                checks.append(old_base.absent(*key))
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


def pin(store, clock, owner, run_id, revision):
    """Operator only. Keep the stopped run's own ledger as the editorial ledger for good.

    The server must already name it, and the current row must still be at `revision`.
    That row is all that changes. No request, schedule or deployment calls this.
    """
    marker = store.get(*CURRENT)
    if not owner or marker.get("owner") != digest(encoded(owner)):
        raise ApiError(403, "FORBIDDEN")
    base = Window(store, run_id)
    if (
        base.ledger_id != run_id
        or marker.get("run_id") != run_id
        or any(type(r) is not int or r < 1 for r in (revision, marker.get("revision")))
        or marker["revision"] != revision
        or "ledger_id" in marker
        or "legacy_issues" in marker
    ):
        raise ApiError(409, "UNAVAILABLE")
    setup = Run(base, clock, marker).check(stopped=True)
    own = base.prefix + "SETUP", "READY"
    copy = base.get(*own)
    if (
        "paused" not in setup
        or copy.get("grant") != setup["grant"]
        or "revoked" in copy
        or _unresolved(store, base)
    ):
        raise ApiError(409, "UNAVAILABLE")
    checks = [
        same_revision(base, ("SETUP", "READY"), setup["revision"]),
        same_revision(base, own, copy.get("revision")),
    ]
    for purpose in ("early", "daily"):
        other = Store(store.client, OperationsLedger(purpose))
        row = other.get("SETUP", "READY")
        if row and not (
            "paused" in row or "revoked" in row or closed(clock.now(), row.get("until"))
        ):
            raise ApiError(409, "UNAVAILABLE")  # Two ledgers must never be in use at once.
        checks.append(
            other.expect("SETUP", "READY", row.get("revision"))
            if row
            else other.absent("SETUP", "READY")
        )
    legacy_issues = build_legacy_issues(
        list(store.query(base.prefix + "ISSUE", "")),
        list(store.query(base.prefix + "NEWS", "")),
        expected_grant=setup["grant"],
        real_now=clock.now(),
    )
    new_marker = dict(marker, ledger_id=run_id)
    if legacy_issues:
        new_marker["legacy_issues"] = legacy_issues
    if ddb_item_size(pack(dict(new_marker, revision=marker["revision"] + 1))) > MAX_ITEM_BYTES:
        raise ApiError(409, "UNAVAILABLE")
    base.commit(new_marker, extra_checks=checks)
    return current(store, clock, owner, stopped=True)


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
        self.run.base.confirm()
        if pk.startswith("READ#"):
            if self.run.marker.get("ledger_id") != self.run.base.ledger_id or not allowed_read_pk(
                pk, self.run.base.ledger_id
            ):
                raise Hold("PURPOSE_DENIED")
            return pk
        # The day's spending is one row for every run, so starting over never resets the limit.
        return ("" if pk.startswith("PROBE_DAY#") else self.prefix) + super().partition(pk)

    def check(self):
        self.run.check()

    @property
    def target(self):
        return self.run.target

    def _early_expiry(self):
        return None  # The December limit never applies here. commit() sets every end.

    def _extra_checks(self):
        setup = self.run.check()
        return [
            self.run.unchanged(),
            same_revision(self.run.base, ("SETUP", "READY"), setup["revision"]),
        ]

    def erase(self, kind, request):
        key = request.get("Key", {}) if isinstance(request, dict) else {}
        pk_attr = key.get("pk", {}) if isinstance(key, dict) else {}
        pk = pk_attr.get("S", "") if isinstance(pk_attr, dict) else ""
        if isinstance(pk, str) and pk.startswith("READ#"):
            self.partition(pk)
            if read_kind(pk) in ("STOP", "ISSUE"):
                raise Hold("PURPOSE_DENIED")
        self._transact([{kind: request}, *self._extra_checks()])

    def _logical(self, row):
        """AWS TTL deletes late. Hide a text from the moment it ends, in real time."""
        if not row:
            return {}
        key = row["pk"], row["sk"]
        if read_kind(key[0]) in ("ISSUE", "STOP"):
            self._expired.pop(key, None)
            return row
        end = row.pop("expires_at", None)
        kind = _kind(*key)
        if kind != "record":
            if type(end) is not int:
                return {}  # A text without an end is unusable, and nothing may replace it.
            if self.run.clock.now().timestamp() >= end:
                if type(row.get("revision")) is int:
                    self._expired[key] = row["revision"]
                return {}
            self._ends[key] = end
        self._expired.pop(key, None)
        if kind == "read_news":
            row["expires_at"] = end
        elif self.expiry_field in row:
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

    def check_openai_stops(self, at=None):
        now_ms = millis(self.run.clock.now())
        for scope in ("openai", "dev_openai"):
            stop = self.get("PROBE_STOP", scope)
            if stop.get("stopped"):
                reason = stop.get("reason") if scope == "openai" else None
                known = reason in ("AUTH_BLOCKED", "BILLING_BLOCKED", "COST_OVERRUN")
                raise Hold(reason if known else "ROUTE_BLOCKED")
            if stop.get("retry_at", 0) > now_ms:
                raise Hold("RETRY_BLOCKED")

    def _material_end(self, row, now, limit, *, dry_run=False):
        """The first of 30 days, the inputs, the article's rights and every earlier end."""
        key = row["pk"], row["sk"]
        ends = [int((now + RETENTION).timestamp())]
        if limit is not None:
            ends.append(int(limit.timestamp()))
        if row.get("revision", 0):
            if key in self._ends:
                ends.append(self._ends[key])
            elif dry_run:
                existing = super().get(*key)
                existing_end = existing.get("expires_at")
                if type(existing_end) is not int or now.timestamp() >= existing_end:
                    raise Hold("PERMISSION_CHANGED")
                ends.append(existing_end)
            else:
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

    def _prepare_physical(self, rows, *, dry_run=False):
        now = utc(self.run.clock.now())
        io = rehearsal.get()
        limit = None
        if io is not None and io.store is self and io.inputs is not None:
            io.check()
            limit = io.retention_deadline()
        physical = []
        news_ends: dict[str, int] = {}
        read_news_indices: list[int] = []
        for row in rows:
            key = row["pk"], row["sk"]
            if key[0].startswith("READ#"):
                self.partition(key[0])
            rk = read_kind(key[0])
            if rk == "STOP":
                validate_stop_row(row)
            elif rk == "ISSUE":
                validate_issue_row(row)
            elif rk == "NEWS":
                validate_read_news_row(row, now, max_retention=RETENTION)
            kind = _kind(*key)
            if kind == "read_news":
                if key in self._expired:
                    raise Hold("PURPOSE_DENIED")
                read_news_indices.append(len(physical))
                physical.append(dict(row))
                continue
            saved = {k: v for k, v in row.items() if k != "expires_at"}
            if "expires_at" in row:
                # The worker's own expiry follows the simulated clock. AWS reads the real one.
                saved[self.expiry_field] = row["expires_at"]
            if kind == "timed":
                saved["expires_at"] = row["expires_at"]
            elif kind == "material":
                end = self._material_end(row, now, limit, dry_run=dry_run)
                if (
                    key[0] == "NEWS"
                    and row.get("state") != "HIDDEN"
                    and stop_pk(self) is not None
                    and type(row.get("published_revision")) is int
                    and row["published_revision"] >= 1
                ):
                    body_pk = read_pk(self.target["ledger"], "NEWS")
                    body_sk = read_news_sk(key[1], row["published_revision"], question=False)
                    phys_body = Store.get(self, body_pk, body_sk)
                    body_end = phys_body.get("expires_at") if phys_body else None
                    if type(body_end) is int and now.timestamp() < body_end and end < body_end:
                        raise Hold("PERMISSION_CHANGED")
                saved.update(expires_at=end, retention_until=end)
                if key[0] == "NEWS":
                    news_ends[key[1]] = end
            if not row.get("revision") and key in self._expired:
                if key[0] == "NEWS":
                    raise Hold("PURPOSE_DENIED")
                saved["revision"] = self._expired[key]
            physical.append(saved)
        for idx in read_news_indices:
            saved = physical[idx]
            article_id = saved["id"]
            ends = [saved["expires_at"], int((now + RETENTION).timestamp())]
            if limit is not None:
                ends.append(int(limit.timestamp()))
            if article_id in news_ends:
                ends.append(news_ends[article_id])
            if ("NEWS", article_id) in self._ends:
                ends.append(self._ends[("NEWS", article_id)])
            if article_id in self._source_ends:
                ends.append(self._source_ends[article_id])
            end = min(ends)
            if type(end) is not int or now.timestamp() >= end:
                raise Hold("PERMISSION_CHANGED")
            saved["expires_at"] = end
            saved["retention_until"] = end
        return physical

    def plan_commit(self, *rows, **conditions):
        """Build the exact physical TransactItems list without writing or mutating state."""
        physical = self._prepare_physical(rows, dry_run=True)
        return super().plan_commit(*physical, **conditions)

    def commit(self, *rows, **conditions):
        physical = self._prepare_physical(rows, dry_run=False)
        super().commit(*physical, **conditions)
        for row, saved in zip(rows, physical, strict=True):
            row["revision"] = saved["revision"]
            key = row["pk"], row["sk"]
            self._expired.pop(key, None)
            if "expires_at" in saved:
                self._ends[key] = saved["expires_at"]
                if _kind(*key) == "read_news":
                    row["expires_at"] = saved["expires_at"]
            if "retention_until" in saved:
                row["retention_until"] = saved["retention_until"]


def session(run):
    run.check()
    at = utc(datetime.fromisoformat(run.marker["manual_now"])).astimezone(JST)
    if at.date() != run.day:
        raise ApiError(409, "UNAVAILABLE")
    store = Scoped(run)
    return store, BusinessClock(at), runtime.active(store, at)


def sync_manual_setup(store, mutate, *, stopped=False, stop_digest=None, check_digest=None):
    """Apply a source-permission change atomically across OWNER_SETUP, Scoped SETUP, CURRENT.rules and STOP.

    On plain daily/early stores, mutates and commits SETUP/READY directly with no STOP.
    On manual Run/Scoped stores, commits through Window (`run.base.commit`) so `Scoped._extra_checks()`
    never duplicates CURRENT/OWNER_SETUP keys. Preserves `paused` on OWNER_SETUP.
    """
    if isinstance(store, Window):
        raise Hold("PURPOSE_DENIED")
    run = store if isinstance(store, Run) else (store.run if isinstance(store, Scoped) else None)
    if run is None:
        binding = store.get("SETUP", "READY")
        result = mutate(binding)
        if len(encoded(binding)) > 340_000:
            raise Hold("INVALID_PERMISSION")
        store.commit(binding)
        return result
    owner_setup = run.check(stopped=stopped)
    scoped_key = run.base.prefix + "SETUP"
    scoped_setup = without_end("SETUP", "READY", run.base.get(scoped_key, "READY"))
    if (
        not scoped_setup
        or scoped_setup.get("grant") != owner_setup["grant"]
        or "revoked" in scoped_setup
        or rules(dict(scoped_setup, pk="SETUP")) != rules(owner_setup)
    ):
        raise Hold("PERMISSION_CHANGED")
    owner_copy = deepcopy(owner_setup)
    scoped_copy = deepcopy(dict(scoped_setup, pk="SETUP"))
    owner_result = mutate(owner_copy)
    scoped_result = mutate(scoped_copy)
    if (
        owner_result != scoped_result
        or rules(owner_copy) != rules(scoped_copy)
        or ("paused" in owner_copy) != ("paused" in owner_setup)
    ):
        raise Hold("PERMISSION_CHANGED")
    if len(encoded(owner_copy)) > 340_000 or len(encoded(scoped_copy)) > 340_000:
        raise Hold("INVALID_PERMISSION")
    target = run.target
    pk = stop_pk(run) if target is not None else None
    if check_digest is not None:
        check_value = check_digest(owner_result) if callable(check_digest) else check_digest
        if pk is not None and is_source_stopped(run.base, check_value, pk=pk):
            raise Hold("INVALID_PERMISSION")
    stop_rows, stop_checks = (), ()
    if stop_digest is not None and pk is not None:
        digest_value = stop_digest(owner_result) if callable(stop_digest) else stop_digest
        stop_rows, stop_checks = source_stop_write(
            run.base, digest_value, millis(run.clock.now()), pk=pk
        )
    extra_checks = [run.base.expect(p, s, r) for p, s, r in stop_checks]
    new_marker = dict(run.marker, rules=digest(encoded(rules(owner_copy))))
    scoped_row = dict(scoped_copy, pk=scoped_key)
    run.base.commit(new_marker, owner_copy, scoped_row, *stop_rows, extra_checks=extra_checks)
    return owner_result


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
        or issue.get("target") != run.target
        or result["state"] in ("FAILED", "CONFLICT")
    ):
        raise ApiError(409, "UNAVAILABLE")
    _save(run, clock.now())
    return result
