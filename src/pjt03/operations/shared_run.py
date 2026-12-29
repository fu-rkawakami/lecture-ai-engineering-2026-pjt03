"""Offline clock control. The rehearsal delegates business decisions to the daily worker."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from pjt03.adapters.dynamo import Store, pack
from pjt03.common.clock import JST, Clock, millis, utc
from pjt03.common.config import Hold, OperationsLedger, digest, encoded
from pjt03.common.rehearsal import rehearsal
from pjt03.daily import early
from pjt03.daily.desk import minute
from pjt03.operations import manual, runtime
from pjt03.operations.owner_window import Window, extension_check
from pjt03.reader.contract import ApiError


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
        self.base_expires = run.marker["expires_at"]
        self.extension = run.extension
        self.session_until = run.session_until
        self.expires = (
            self.extension.expires_at if self.extension is not None else run.marker["expires_at"]
        )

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
        if row:
            now_utc = utc(self.run.clock.now())
            if now_utc >= self.session_until:
                if row["pk"] == "OP":
                    return {}
                raise ApiError(409, "UNAVAILABLE")
            phys_exp = row.pop("expires_at", 0)
            if type(phys_exp) is not int or phys_exp > self.expires:
                raise ApiError(409, "UNAVAILABLE")
            if row["pk"] in ("SETUP", "CONTROL"):
                if self.extension is not None and phys_exp == self.base_expires:
                    pass
                elif now_utc >= datetime.fromtimestamp(phys_exp, UTC):
                    raise ApiError(409, "UNAVAILABLE")
            elif row["pk"] == "OP":
                if now_utc >= datetime.fromtimestamp(phys_exp, UTC):
                    return {}
            else:
                expired_data = now_utc >= datetime.fromtimestamp(phys_exp, UTC) or (
                    "retention_until" in row
                    and (
                        type(row["retention_until"]) is not int
                        or now_utc >= datetime.fromtimestamp(row["retention_until"], UTC)
                    )
                )
                if expired_data:
                    if self.extension is not None:
                        return {}
                    raise ApiError(409, "UNAVAILABLE")
            if self.expiry_field in row:
                row["expires_at"] = row.pop(self.expiry_field)
        return row

    def get(self, pk, sk):
        return self._logical(super().get(pk, sk))

    def query(self, pk, prefix):
        for row in super().query(pk, prefix):
            logical = self._logical(row)
            if logical:
                yield logical

    def commit(self, *rows, **conditions):
        # AWS TTL runs on wall time. Virtual purge compares the original application expiry.
        cap_s = self.expires
        bounded = False
        io = rehearsal.get()
        if io is not None and getattr(io, "store", None) is self and getattr(io, "inputs", None):
            io.check()
            ret_dt = io.retention_deadline()
            if utc(self.run.clock.now()) >= ret_dt:
                raise Hold("PERMISSION_CHANGED")
            cap_s = min(cap_s, int(ret_dt.timestamp()))
            bounded = ret_dt < self.session_until
        physical = []
        for row in rows:
            row_cap = (
                min(cap_s, self.base_expires)
                if row["pk"] in ("CACHE", "DISCOVERY_BOARD", "QA_HOLD", "EARLY_RECOVERY")
                or row["pk"].startswith("INBOX#")
                else cap_s
            )
            saved = dict(row, expires_at=row_cap)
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
        super().commit(*physical, **conditions)
        for row, saved in zip(rows, physical, strict=True):
            row["revision"] = saved["revision"]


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
