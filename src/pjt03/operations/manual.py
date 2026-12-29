"""Owner-only, manually dated run. No web or scheduled command advances the clock."""

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

from pjt03.common.clock import JST, millis, utc
from pjt03.common.config import OperationsLedger, digest, encoded
from pjt03.daily import early
from pjt03.daily.desk import minute
from pjt03.daily.policy import OWNER_STOP
from pjt03.operations import manual_review, runtime
from pjt03.operations.insights import aggregate, attach_visibility
from pjt03.operations.manual_collection import reports
from pjt03.operations.owner_window import Window, active_extension
from pjt03.operations.products import PublishedDesk
from pjt03.operations.runtime import active
from pjt03.reader.contract import ApiError

START = date(2026, 12, 18)
KEY = ("SETUP", "OWNER_RUN")


def start(store, clock, owner):
    """Offline only. Create once and never overwrite a run on retry."""
    if store.settings != OperationsLedger("early") or not owner:
        raise ApiError(403, "FORBIDDEN")
    permit = active(store, clock.now())
    store.commit(
        dict(
            pk=KEY[0],
            sk=KEY[1],
            owner=digest(encoded(owner)),
            run_id=uuid4().hex,
            grant=permit.grant,
            day=START.isoformat(),
            expires_at=min(permit.until // 1000, int(early.STOP.timestamp())),
        ),
        active_grant=permit.grant,
    )


def current(store, clock, owner):
    if store.settings != OperationsLedger("early"):
        return None
    marker = store.get(*KEY)
    if not marker:
        return None
    if isinstance(store, Window):
        if (
            marker.get("owner") != digest(encoded(owner))
            or marker.get("shared_daily") is not True
            or marker.get("run_id") != store.run_id
        ):
            raise ApiError(403, "FORBIDDEN")
        ext = active_extension(store, owner=owner, marker=marker)
        session_end = ext.extended_until if ext is not None else utc(OWNER_STOP)
        expected_ttls = (
            (int(OWNER_STOP.timestamp()), ext.expires_at)
            if ext is not None
            else (int(OWNER_STOP.timestamp()),)
        )
        control = store.get("CONTROL", "PERMISSION")
        permit = runtime.permit_for(store, control.get("data"))
        permit.check_session(clock.now(), session_end)
        if (
            marker.get("grant") != permit.grant
            or marker.get("expires_at") not in expected_ttls
            or utc(clock.now()) >= session_end
            or not START <= date.fromisoformat(marker["day"]) <= early.LAST.date()
        ):
            raise ApiError(403, "FORBIDDEN")
        return Run(store, clock, permit, marker, extension=ext, session_until=session_end)
    permit = active(store, clock.now())
    if (
        marker["owner"] != digest(encoded(owner))
        or marker["grant"] != permit.grant
        or clock.now().timestamp() >= marker["expires_at"]
        or not START <= date.fromisoformat(marker["day"]) <= early.LAST.date()
    ):
        raise ApiError(403, "FORBIDDEN")
    return Run(store, clock, permit, marker)


class Run:
    """Read each frozen partition by run ID. No fallback to the live ledger."""

    def __init__(self, store, clock, permit, marker, *, extension=None, session_until=None):
        self.base = store
        self.settings = store.settings
        self.clock = clock
        self.permit = permit
        self.marker = marker
        self.extension = extension
        self.session_until = (
            utc(session_until)
            if session_until is not None
            else datetime.fromtimestamp(marker["expires_at"], UTC)
        )
        self.day = date.fromisoformat(marker["day"])
        self.cache = {}

    def check(self):
        now = self.clock.now()
        if isinstance(self.base, Window):
            ext = active_extension(self.base, marker=self.marker)
            if ext != self.extension:
                raise ApiError(409, "UNAVAILABLE")
            session_end = ext.extended_until if ext is not None else utc(OWNER_STOP)
            self.permit.check_session(now, session_end)
            if utc(now) >= session_end or self.base.get(*KEY) != self.marker:
                raise ApiError(409, "UNAVAILABLE")
            return
        self.permit.check(now)
        if now.timestamp() >= self.marker["expires_at"] or self.base.get(*KEY) != self.marker:
            raise ApiError(409, "UNAVAILABLE")

    def query(self, pk, prefix):
        if pk not in self.cache:
            key = f"RUN#{self.marker['run_id']}#{pk}"
            part = self.base.get("OWNER_PRODUCTS", key)
            if part and (
                part["grant"] != self.permit.grant
                or part["day"] != self.marker["day"]
                or not self.clock.now().timestamp()
                < part["expires_at"]
                <= self.marker["expires_at"]
            ):
                raise ApiError(409, "UNAVAILABLE")
            self.cache[pk] = part["rows"] if part else []
        return (r for r in self.cache[pk] if r["sk"].startswith(prefix))

    def get(self, pk, sk):
        if (pk, sk) == ("SETUP", "READY"):
            return self.base.get(pk, sk)
        if pk == "ISSUE":
            target = date.fromisoformat(sk)
            day = target - timedelta(days=1)
            review = self.marker.get("reviews", {}).get(str(day), {})
            if target <= self.day and "issued" in review:
                return dict(
                    grant=self.permit.grant,
                    at=millis(minute(target, 7)),
                    partial=False,
                    pending=False,
                    ids=[manual_review._id(self, k, day) for k in review["issued"]],
                )
        return next((r for r in self.query(pk, sk) if r["sk"] == sk), {})

    def desk(self):
        return ManualDesk(self, self.clock, self.permit, self.marker["owner"])

    def dashboard(self):
        desk = self.desk()
        articles = desk.admin()
        listing, _ = desk.listing()
        start = max(START, self.day - timedelta(days=6))
        dates = [
            (start + timedelta(days=i)).isoformat() for i in range((self.day - start).days + 1)
        ]
        # Manual morning counts belong to their original collection, never to daily metrics.
        dates = [d for d in dates if self.get("NIGHT", d) or any(self.query("ISSUE", d))]
        result = dict(
            server_now=utc(self.clock.now()).astimezone(JST).isoformat(),
            manual_day=self.day.isoformat(),
            collections=reports(self),
            early=True,
            control=None,
            sources=[],
            articles=articles,
            reviews=[],
            metrics=dict(
                published=len(listing),
                answers=0,
                views=0,
                spent_micro_usd=0,
                last_monitor="本日未確認",
                monitor_day=self.day.isoformat(),
                budget_status=None,
            ),
        )
        if dates:
            result["insights"] = aggregate(self, dates, self.permit.grant)
            attach_visibility(result["insights"], listing)
        self.check()
        return result


class ManualDesk(PublishedDesk):
    def _records(self):
        return manual_review.published(self.store)

    def _features(self):
        for row in super()._features():
            yield dict(row, private_feature=False)

    def now(self):
        if str(self.store.day) in self.store.marker.get("collected_days", []):
            return minute(self.store.day, 18, 3)
        if self.store.get("ISSUE", str(self.store.day)):
            return minute(self.store.day, 7)
        return minute(self.store.day, 0)

    def check(self, now, expected=None):
        self.store.check()
        super().check(self.clock.now(), expected)


def advance(store, clock, owner, target: date):
    """Offline only. Require an explicit target so a retry cannot skip a day."""
    run = current(store, clock, owner)
    if not run or not run.day + timedelta(days=1) == target <= early.LAST.date():
        raise ApiError(409, "UNAVAILABLE")
    run.check()
    if run.marker.get("shared_daily"):
        from pjt03.operations.shared_run import advance as next_issue

        return next_issue(run, target)
    reviews, revision = manual_review.close_day(run, target)
    updated = dict(run.marker, day=target.isoformat())
    if reviews:
        updated["reviews"] = reviews
    run.check()
    store.commit(updated, active_grant=run.permit.grant, setup_revision=revision)
