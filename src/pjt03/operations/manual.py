"""Owner-only, manually dated run. No web or scheduled command advances the clock."""

from datetime import date

from pjt03.adapters.dynamo import Store
from pjt03.common.config import Hold, OperationsLedger, digest, encoded
from pjt03.operations import runtime
from pjt03.operations.owner_window import CURRENT, Window, ledger_id, same_revision
from pjt03.reader.contract import ApiError


def rules(setup):
    # New live editions add article-specific approvals. Neither those decisions nor
    # their revision numbers are authority for the isolated worker. A stop is checked apart.
    return {
        k: v
        for k, v in setup.items()
        if k not in {"release_grants", "press_grants", "primary_approvals", "revision", "paused"}
    }


def current(store, clock, owner, *, stopped=False):
    """Open the run named by the fixed row. Only the session status may open a stopped one."""
    if store.settings != OperationsLedger("early"):
        return None
    ledger = ledger_id()
    marker = store.get(*CURRENT)
    if not marker and ledger is None:
        return None
    if marker and marker["owner"] != digest(encoded(owner)):
        raise ApiError(403, "FORBIDDEN")
    if marker.get("ledger_id") != ledger:
        raise ApiError(409, "UNAVAILABLE")  # Only one of the two is pinned, or they disagree.
    if not isinstance(store, Window):
        store = Window(store, marker["run_id"])
    elif store.run_id != marker["run_id"]:
        raise ApiError(409, "RUN_CHANGED")
    run = Run(store, clock, marker)
    run.check(stopped=stopped)
    return run


def named(run, run_id):
    """Refuse a request unless the run ID it was made with is still the current one."""
    if not run or run.marker["run_id"] != run_id:
        raise ApiError(409, "RUN_CHANGED")
    return run


class Run:
    """Verified handle for the current run. Its permission has no closing date."""

    def __init__(self, store, clock, marker):
        self.base = store
        self.settings = store.settings
        self.clock = clock
        self.marker = marker
        self.permit = runtime.permit_for(store, store.get("CONTROL", "PERMISSION").get("data"))
        self.day = date.fromisoformat(marker["day"])

    @property
    def target(self):
        """Who an approval given in this run is for. None before the ledger is pinned.

        The current row and the server decide it. Only the owner can read a pinned ledger.
        """
        if self.marker.get("ledger_id") != self.base.ledger_id:
            raise Hold("PURPOSE_DENIED")
        if self.base.ledger_id is None:
            return None
        return dict(ledger=self.base.ledger_id, run=self.marker["run_id"], readers="owner")

    def check(self, *, stopped=False):
        """Return the verified permission row, so that a write can pin the revision just read."""
        marker = self.base.get(*CURRENT)
        if marker.get("run_id") != self.marker["run_id"]:
            raise ApiError(409, "RUN_CHANGED")
        if marker != self.marker:
            raise ApiError(409, "UNAVAILABLE")
        setup = self.base.get("SETUP", "READY")
        if (
            not setup
            or not setup["grant"] == self.marker["grant"] == self.permit.grant
            or digest(encoded(rules(setup))) != self.marker["rules"]
            or "revoked" in setup
            or ("paused" in setup and not stopped)
        ):
            latest = self.base.get(*CURRENT)
            if latest.get("run_id") != self.marker["run_id"]:
                raise ApiError(409, "RUN_CHANGED")
            if latest != self.marker:
                raise ApiError(409, "UNAVAILABLE")
            raise Hold("PERMISSION_CHANGED")
        return setup

    def refresh(self):
        """Accept a newer CURRENT row only when nothing except `rules` and `revision` changed."""
        marker = self.base.get(*CURRENT)
        if marker.get("run_id") != self.marker["run_id"]:
            raise ApiError(409, "RUN_CHANGED")
        if {k: v for k, v in marker.items() if k not in {"rules", "revision"}} != {
            k: v for k, v in self.marker.items() if k not in {"rules", "revision"}
        }:
            raise ApiError(409, "UNAVAILABLE")
        rev = marker.get("revision")
        old_rev = self.marker.get("revision")
        if (
            type(rev) is not int
            or type(old_rev) is not int
            or rev < old_rev
            or (rev == old_rev and marker != self.marker)
            or type(marker.get("rules")) is not str
            or not marker["rules"].strip()
        ):
            raise ApiError(409, "UNAVAILABLE")
        previous = self.marker
        self.marker = marker
        try:
            return self.check()
        except Exception:
            self.marker = previous
            raise

    def unchanged(self):
        """The condition that the current row, its run and its ledger are still those checked."""
        return same_revision(self.base, CURRENT, self.marker["revision"])


def switch(store, clock, owner, run_id, *, enabled):
    """Operator procedure. Stop or resume exactly this run, then read the state back."""
    run = named(current(store, clock, owner, stopped=True), run_id)
    setup = run.check(stopped=True)
    if enabled is ("paused" in setup):
        body = dict(revision=setup["revision"], enabled=enabled)
        runtime.toggle(run.base, clock.now(), body, extra_checks=[run.unchanged()])
    return run.check(stopped=True)


def plain(store):
    return Store(store.client, store.settings)
