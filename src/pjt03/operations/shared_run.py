"""Offline clock control. The rehearsal delegates business decisions to the daily worker."""

from datetime import datetime, timedelta
from uuid import uuid4

from pjt03.adapters.dynamo import Store, pack
from pjt03.common.clock import JST, Clock, millis, utc
from pjt03.common.config import OperationsLedger, digest, encoded
from pjt03.daily import early
from pjt03.daily.desk import minute
from pjt03.operations import manual, runtime
from pjt03.operations.owner_window import Window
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
        self.expires = run.marker["expires_at"]

    def partition(self, pk):
        return self.prefix + super().partition(pk)

    def check(self):
        self.run.check()
        _revision(self.run)

    def _early_expiry(self):
        if isinstance(self.run.base, Window):
            return min(self.expires, self.run.permit.until // 1000)
        return super()._early_expiry()

    def _extra_checks(self):
        self.run.check()
        return [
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

    def _logical(self, row):
        if row:
            if self.run.clock.now().timestamp() >= row.pop("expires_at", 0):
                if row["pk"] == "OP":
                    return {}
                raise ApiError(409, "UNAVAILABLE")
            if self.expiry_field in row:
                row["expires_at"] = row.pop(self.expiry_field)
        return row

    def get(self, pk, sk):
        return self._logical(super().get(pk, sk))

    def query(self, pk, prefix):
        for row in super().query(pk, prefix):
            yield self._logical(row)

    def commit(self, *rows, **conditions):
        # AWS TTL runs on wall time. Virtual purge compares the original application expiry.
        physical = []
        for row in rows:
            saved = dict(row, expires_at=self.expires)
            if "expires_at" in row:
                saved[self.expiry_field] = row["expires_at"]
                if row["pk"] == "OP":
                    saved["expires_at"] = min(self.expires, row["expires_at"])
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
    run.base.commit(
        dict(run.marker, day=str(at.date()), manual_now=at.isoformat()),
        active_grant=run.permit.grant,
        setup_revision=_revision(run),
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
