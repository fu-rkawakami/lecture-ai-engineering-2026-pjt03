"""Owner-only, manually dated run. No web or scheduled command advances the clock."""

from datetime import UTC, date, datetime, timedelta

from pjt03.common.clock import utc
from pjt03.common.config import OperationsLedger, digest, encoded
from pjt03.daily import early
from pjt03.daily.policy import OWNER_STOP
from pjt03.operations import runtime
from pjt03.operations.owner_window import Window, active_extension
from pjt03.operations.runtime import active
from pjt03.reader.contract import ApiError

START = date(2026, 12, 18)
KEY = ("SETUP", "OWNER_RUN")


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
    """Verified handle for an active SETUP/OWNER_RUN marker, permit, and session deadline."""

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


def advance(store, clock, owner, target: date):
    """Offline only. Require an explicit target so a retry cannot skip a day."""
    run = current(store, clock, owner)
    if not run or not run.day + timedelta(days=1) == target <= early.LAST.date():
        raise ApiError(409, "UNAVAILABLE")
    run.check()
    if run.marker.get("shared_daily"):
        from pjt03.operations.shared_run import advance as next_issue

        return next_issue(run, target)
    raise ApiError(409, "UNAVAILABLE")
