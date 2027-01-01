"""Offline clock control. The rehearsal delegates business decisions to the daily worker."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from pjt03.adapters.dynamo import Store, pack
from pjt03.common.clock import JST, Clock, millis, utc
from pjt03.common.config import Hold, OperationsLedger, digest, encoded
from pjt03.common.rehearsal import rehearsal
from pjt03.daily import early
from pjt03.daily.desk import minute
from pjt03.daily.policy import OWNER_STOP
from pjt03.operations import manual, runtime
from pjt03.operations.owner_window import Window, extension_check
from pjt03.reader.contract import ApiError

_MANAGEMENT_PKS = frozenset({"SETUP", "CONTROL"})
_SESSION_PKS = frozenset(
    {
        "OP",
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
        "DECISION",
    }
)
_TEMP_MATERIAL_PKS = frozenset({"CACHE", "DISCOVERY_BOARD", "QA_HOLD", "EARLY_RECOVERY"})


def _expires_individually(pk, sk):
    return pk == "OP" or (pk == "STATS" and sk.startswith("INTEREST#"))


def _row_category(pk: str) -> str:
    if pk in _MANAGEMENT_PKS:
        return "management"
    if pk in _SESSION_PKS or pk.startswith(("PROBE#", "PROBE_DAY#", "DECISION#")):
        return "session"
    return "material"


def _is_temp_material(pk: str) -> bool:
    return pk in _TEMP_MATERIAL_PKS or pk.startswith("INBOX#")


def _safety_history(pk):
    return pk in ("PROBE_STOP", "PROBE_PENDING") or pk.startswith(("PROBE#", "PROBE_DAY#"))


class BusinessClock(Clock):
    def __init__(self, at):
        self.at = at

    def now(self):
        return self.at


def _prefix(marker):
    return "SIM#" + marker["run_id"] + "#"


def _rules(setup):
    # New live editions add article-specific approvals. Neither those decisions nor
    # their revision numbers are authority for the isolated worker.
    return {
        k: v
        for k, v in setup.items()
        if k not in {"release_grants", "press_grants", "primary_approvals", "revision"}
    }


def _revision(run):
    setup = run.base.get("SETUP", "READY")
    if digest(encoded(_rules(setup))) != run.marker["rules"]:
        raise ApiError(409, "UNAVAILABLE")
    return setup["revision"]


def start(store, clock, owner, *, replace_revision=None):
    """Never import decisions, drafts, budgets or old model outputs. Explicit CAS for cutover."""
    if store.settings != OperationsLedger("early") or not owner or isinstance(store, Scoped):
        raise ApiError(403, "FORBIDDEN")
    prior = manual.current(store, clock, owner)
    archive = []
    if isinstance(store, Window) and (prior or replace_revision is not None):
        raise ApiError(409, "UNAVAILABLE")
    if prior or replace_revision is not None:
        if (
            not prior
            or type(replace_revision) is not int
            or prior.marker["revision"] != replace_revision
        ):
            raise ApiError(409, "UNAVAILABLE")
        archive.append(
            dict(
                pk="OWNER_PRODUCTS",
                sk="ARCHIVE#" + prior.marker["run_id"],
                marker=prior.marker,
                expires_at=prior.marker["expires_at"],
            )
        )
    setup = store.get("SETUP", "READY")
    control = store.get("CONTROL", "PERMISSION")
    permit = runtime.active(store, clock.now())
    expires = permit.until // 1000
    if not isinstance(store, Window):
        expires = min(expires, int(minute(early.LAST.date(), 7, 15).timestamp()))
    if prior:
        expires = min(expires, prior.marker["expires_at"])
    if clock.now().timestamp() >= expires:
        raise ApiError(403, "FORBIDDEN")
    marker = dict(
        pk=manual.KEY[0],
        sk=manual.KEY[1],
        owner=digest(encoded(owner)),
        run_id=store.run_id if isinstance(store, Window) else uuid4().hex,
        grant=permit.grant,
        day=str(manual.START),
        shared_daily=True,
        policy_day=str(
            min(clock.now().astimezone(JST).date() + timedelta(days=1), early.LAST.date())
        ),
        as_of_ms=millis(clock.now()),
        manual_now=minute(manual.START, 0).isoformat(),
        expires_at=expires,
        revision=replace_revision or 0,
        rules=digest(encoded(_rules(setup))),
    )
    snapshots = []
    for row in (setup, control):
        copy = dict(row, pk=_prefix(marker) + row["pk"], expires_at=expires)
        copy.pop("revision")
        if row is setup:
            copy = dict(_rules(row), pk=copy["pk"], expires_at=expires, primary_approvals=[])
        snapshots.append(copy)
    store.commit(
        marker, *snapshots, *archive, active_grant=permit.grant, setup_revision=setup["revision"]
    )


class Scoped(Store):
    expiry_field = "sim_expires"
    review_limit = 20
    publish_all_approved = True

    def __init__(self, run):
        super().__init__(run.base.client, run.base.settings)
        self.run = run
        self.prefix = _prefix(run.marker)
        if isinstance(run.base, Window) and self.prefix != run.base.prefix:
            raise ApiError(403, "FORBIDDEN")
        self.base_expires = (
            int(OWNER_STOP.timestamp())
            if isinstance(run.base, Window)
            else run.marker["expires_at"]
        )
        self.extension = run.extension
        self.session_until = run.session_until
        self.expires = (
            self.extension.expires_at if self.extension is not None else run.marker["expires_at"]
        )
        self._observed_expiry: dict[tuple[str, str], int] = {}
        self._hidden_revisions: dict[tuple[str, str], int] = {}

    def partition(self, pk):
        return self.prefix + super().partition(pk)

    def check(self):
        self.run.check()
        _revision(self.run)

    def _early_expiry(self):
        if isinstance(self.run.base, Window):
            return self.expires
        return super()._early_expiry()

    def _extra_checks(self):
        self.run.check()
        checks = [
            dict(
                ConditionCheck=dict(
                    TableName=self.table,
                    Key=pack(dict(pk=self.run.base.partition("SETUP"), sk=key)),
                    ConditionExpression="#rev = :rev",
                    ExpressionAttributeNames={"#rev": "revision"},
                    ExpressionAttributeValues=pack({":rev": version}),
                )
            )
            for key, version in (
                ("OWNER_RUN", self.run.marker["revision"]),
                ("READY", _revision(self.run)),
            )
        ]
        if isinstance(self.run.base, Window) and self.extension is not None:
            checks.append(extension_check(self.run.base, self.extension))
        return checks

    def _logical(self, row):
        if not row:
            return {}
        pk, sk = row["pk"], row["sk"]
        cat = _row_category(pk)
        now_utc = utc(self.run.clock.now())
        if now_utc >= self.session_until:
            if pk == "OP":
                return {}
            raise ApiError(409, "UNAVAILABLE")
        phys_exp = row.pop("expires_at", 0)
        if type(phys_exp) is not int or phys_exp > self.expires:
            raise ApiError(409, "UNAVAILABLE")
        rev = row.get("revision")
        if cat == "management":
            if self.extension is not None and phys_exp == self.base_expires:
                pass
            elif now_utc >= datetime.fromtimestamp(phys_exp, UTC):
                raise ApiError(409, "UNAVAILABLE")
        elif _expires_individually(pk, sk):
            if now_utc >= datetime.fromtimestamp(phys_exp, UTC):
                if type(rev) is int and rev > 0:
                    self._hidden_revisions[(pk, sk)] = rev
                return {}
        elif cat == "session":
            if now_utc >= datetime.fromtimestamp(phys_exp, UTC):
                if self.extension is not None:
                    if type(rev) is int and rev > 0:
                        self._hidden_revisions[(pk, sk)] = rev
                    return {}
                raise ApiError(409, "UNAVAILABLE")
            if _safety_history(pk):
                self._observed_expiry[(pk, sk)] = phys_exp
        else:
            ret = row.get("retention_until")
            expired_ret = "retention_until" in row and (
                type(ret) is not int or now_utc >= datetime.fromtimestamp(ret, UTC)
            )
            if now_utc >= datetime.fromtimestamp(phys_exp, UTC) or expired_ret:
                if type(rev) is int and rev > 0:
                    self._hidden_revisions[(pk, sk)] = rev
                return {}
            self._observed_expiry[(pk, sk)] = min(phys_exp, ret) if type(ret) is int else phys_exp
        self._hidden_revisions.pop((pk, sk), None)
        if self.expiry_field in row:
            row["expires_at"] = row.pop(self.expiry_field)
        return row

    def get(self, pk, sk):
        raw = super().get(pk, sk)
        if not raw:
            self._hidden_revisions.pop((pk, sk), None)
            return {}
        return self._logical(raw)

    def query(self, pk, prefix):
        for row in super().query(pk, prefix):
            logical = self._logical(row)
            if logical:
                yield logical

    def recent_days(self, pk, latest, count):
        for row in super().recent_days(pk, latest, count):
            if logical := self._logical(row):
                yield logical

    def check_openai_stops(self, at):
        for scope in ("openai", "dev_openai"):
            key = ("PROBE_STOP", scope)
            stop = self.get(*key)
            if key in self._hidden_revisions or stop.get("stopped"):
                raise Hold("ROUTE_BLOCKED")
            if stop.get("retry_at", 0) > millis(at):
                raise Hold("RETRY_BLOCKED")

    def _commit_cap(self, row, now_utc: datetime, io_ret_dt: datetime | None) -> tuple[int, bool]:
        pk, sk = row["pk"], row["sk"]
        cat = _row_category(pk)
        if cat == "management" or pk == "PERIOD":
            return self.expires, False
        if cat == "session":
            if self.extension is not None and _safety_history(pk):
                # Never reuse an expired revision, even from a cached, pre-extension row.
                key = (pk, sk)
                if key in self._hidden_revisions:
                    raise Hold("PERMISSION_CHANGED")
                if row.get("revision", 0):
                    if key not in self._observed_expiry:
                        self.get(pk, sk)
                    prior = self._observed_expiry.get(key, 0)
                    if now_utc.timestamp() >= prior:
                        raise Hold("PERMISSION_CHANGED")
                    return min(self.expires, prior), False
            if _expires_individually(pk, sk) and "expires_at" in row:
                return min(self.expires, row["expires_at"]), False
            return self.expires, False
        limit = min(self.expires, self.base_expires) if _is_temp_material(pk) else self.expires
        if (
            pk in ("INBOX#cs.IR", "CACHE", "DISCOVERY_BOARD", "QA_HOLD")
            and isinstance(self.run.base, Window)
            and self.extension is not None
            and now_utc >= utc(OWNER_STOP)
            and io_ret_dt is not None
        ):
            io = rehearsal.get()
            if io is not None and io.store is self:
                limit = min(self.expires, int(io.new_material_deadline().timestamp()))
        bounded = _is_temp_material(pk) and limit < self.expires
        if row.get("revision", 0) > 0:
            prior = self._observed_expiry.get((pk, sk))
            if prior is None:
                raw = super().get(pk, sk)
                if raw:
                    p_exp = raw.get("expires_at")
                    p_ret = raw.get("retention_until")
                    if type(p_exp) is int:
                        prior = min(p_exp, p_ret) if type(p_ret) is int else p_exp
            if prior is not None:
                if now_utc >= datetime.fromtimestamp(prior, UTC):
                    raise Hold("PERMISSION_CHANGED")
                limit = min(limit, prior)
                if prior < self.expires:
                    bounded = True
        if "retention_until" in row:
            ret = row["retention_until"]
            if type(ret) is not int or now_utc >= datetime.fromtimestamp(ret, UTC):
                raise Hold("PERMISSION_CHANGED")
            limit = min(limit, ret)
            if ret < self.expires:
                bounded = True
        if io_ret_dt is not None:
            if now_utc >= io_ret_dt:
                raise Hold("PERMISSION_CHANGED")
            limit = min(limit, int(io_ret_dt.timestamp()))
            if io_ret_dt < self.session_until:
                bounded = True
        if now_utc >= datetime.fromtimestamp(limit, UTC):
            raise Hold("PERMISSION_CHANGED")
        return limit, bounded

    def commit(self, *rows, _period=None, **conditions):
        from .owner_period import _WRITE, PK, marked

        if _period is not _WRITE and any(
            r["pk"] == PK
            or (marked(self) and r["pk"] in ("INBOX#cs.IR", "OWNER_SETUP", "OWNER_CONTROL"))
            for r in rows
        ):
            raise Hold("PERMISSION_DENIED")
        # AWS TTL runs on wall time. Virtual purge compares the original application expiry.
        now_utc = utc(self.run.clock.now())
        io = rehearsal.get()
        if io is not None and getattr(io, "store", None) is self and getattr(io, "inputs", None):
            io.check()
            io_ret_dt = io.retention_deadline()
        else:
            io_ret_dt = None
        physical = []
        for row in rows:
            row_cap, bounded = self._commit_cap(row, now_utc, io_ret_dt)
            saved = dict(row, expires_at=row_cap)
            key = (row["pk"], row["sk"])
            if (
                row["pk"] == "SCHEDULED"
                and row.get("revision", 0) == 0
                and key not in self._hidden_revisions
            ):
                self.get(*key)
            if row.get("revision", 0) == 0 and key in self._hidden_revisions:
                saved["revision"] = self._hidden_revisions[key]
            if bounded:
                saved["retention_until"] = min(saved.get("retention_until", row_cap), row_cap)
            if "expires_at" in row:
                saved[self.expiry_field] = row["expires_at"]
                if row["pk"] == "OP":
                    saved["expires_at"] = min(row_cap, row["expires_at"])
            elif (
                isinstance(self.run.base, Window)
                and self.extension is not None
                and (
                    row["pk"] in ("NEWS", "REVIEW", "INSPECTION")
                    or row["pk"].startswith("DECISION#")
                )
            ):
                saved[self.expiry_field] = min(self.run.permit.until // 1000, row_cap)
            physical.append(saved)
        if marked(self):
            from .period_budget import stamp_settlement

            stamp_settlement(physical)
        super().commit(*physical, **conditions)
        for row, saved in zip(rows, physical, strict=True):
            row["revision"] = saved["revision"]
            key = (row["pk"], row["sk"])
            self._hidden_revisions.pop(key, None)
            if _row_category(row["pk"]) == "material" or _safety_history(row["pk"]):
                self._observed_expiry[key] = saved["expires_at"]


def session(run):
    run.check()
    if not run.marker.get("shared_daily"):
        raise ApiError(409, "UNAVAILABLE")
    _revision(run)
    at = utc(datetime.fromisoformat(run.marker["manual_now"])).astimezone(JST)
    if at.date() != run.day:
        raise ApiError(409, "UNAVAILABLE")
    store = Scoped(run)
    return store, BusinessClock(at), runtime.active(store, at)


def _save(run, at):
    run.check()
    extra = (
        dict(extra_checks=(extension_check(run.base, run.extension),))
        if isinstance(run.base, Window) and run.extension is not None
        else {}
    )
    run.base.commit(
        dict(run.marker, day=str(at.date()), manual_now=at.isoformat()),
        active_grant=run.permit.grant,
        setup_revision=_revision(run),
        **extra,
    )


def move(run, at):
    _, clock, _ = session(run)
    at = utc(at).astimezone(JST)
    if at.date() != run.day or at < clock.now() or at.second or at.microsecond:
        raise ApiError(409, "UNAVAILABLE")
    if at != clock.now():
        _save(run, at)


def execute(run, *, inputs=None):
    store, clock, _ = session(run)
    if "period" in run.marker:
        from .period_budget import active
        from .shared_io import isolated

        with isolated(store, clock, inputs):
            active(rehearsal.get())
    return _dispatch(store, clock, inputs)


def _dispatch(store, clock, inputs):
    from pjt03.operations import worker
    from pjt03.operations.shared_io import isolated

    with isolated(store, clock, inputs):
        return worker.execute(store, clock, dict(scheduled_at=clock.now().isoformat()), lane="job")


def advance(run, target):
    if not run.day + timedelta(days=1) == target <= early.LAST.date():
        raise ApiError(409, "UNAVAILABLE")
    store, clock, _ = session(run)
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
