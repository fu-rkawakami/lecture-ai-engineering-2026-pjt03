"""The owner's permanent manual run. One fixed row names the current run, whose data is isolated."""

import os
import re

from pjt03.adapters.dynamo import Store
from pjt03.common.config import Hold, OperationsLedger
from pjt03.daily.read_model import allowed_read_pk, read_kind, validate_stop_row

CURRENT = ("MANUAL#SETUP", "OWNER_RUN")
SEND_KEY = (CURRENT[0], "SEND")


def without_end(pk, sk, row):
    """A saved row leaves out None. Put back that a manual run's permission has no end."""
    return dict(until=None) | row if row and (pk, sk) == ("SETUP", "READY") else row


def enabled():
    return os.environ.get("MANUAL_ENABLED") == "true"


def ledger_id():
    """The editorial ledger that the server names, or None before the move to one ledger."""
    value = os.environ.get("EDITORIAL_LEDGER_ID")
    if value is not None and not re.fullmatch("[a-f0-9]{32}", value):
        raise Hold("CONFIG_INVALID")
    return value


class Window(Store):
    """Permissions and the stop switch of one run. Articles and attempts need shared_run.Scoped."""

    def __init__(self, store, run_id):
        super().__init__(store.client, store.settings)
        if (
            not enabled()
            or type(store) is not Store
            or store.table != self.table
            or store.settings != OperationsLedger("early")
            or type(run_id) is not str
            or not re.fullmatch("[a-f0-9]{32}", run_id)
        ):
            raise Hold("PURPOSE_DENIED")
        self.run_id = run_id
        self.ledger_id = ledger_id()
        # The only place that names a ledger. The run ID names it only until it is pinned.
        self.prefix = "SIM#" + (self.ledger_id or run_id) + "#"
        self._pending_checks: tuple[dict, ...] = ()

    def confirm(self):
        """Refuse every later key when the server no longer names the ledger opened here."""
        if self.ledger_id != ledger_id():
            raise Hold("PURPOSE_DENIED")

    def partition(self, pk):
        self.confirm()
        if pk in ("SETUP", "CONTROL"):
            return self.prefix + "OWNER_" + pk
        if pk in (CURRENT[0], self.prefix + "SETUP", self.prefix + "CONTROL"):
            return pk
        if allowed_read_pk(pk, self.ledger_id) and read_kind(pk) == "STOP":
            return pk
        raise Hold("PURPOSE_DENIED")

    def get(self, pk, sk):
        return without_end(pk, sk, super().get(pk, sk))

    def _extra_checks(self):
        return list(self._pending_checks)

    def erase(self, kind, request):
        key = request.get("Key", {}) if isinstance(request, dict) else {}
        pk_attr = key.get("pk", {}) if isinstance(key, dict) else {}
        pk = pk_attr.get("S", "") if isinstance(pk_attr, dict) else ""
        if isinstance(pk, str) and pk.startswith("READ#"):
            raise Hold("PURPOSE_DENIED")
        super().erase(kind, request)

    def commit(self, *rows, extra_checks=(), **conditions):
        for row in rows:
            pk = row["pk"]
            if isinstance(pk, str) and pk.startswith("READ#"):
                self.partition(pk)
                validate_stop_row(row)
        self._pending_checks = tuple(extra_checks)
        try:
            super().commit(*rows, **conditions)
        finally:
            self._pending_checks = ()


def window(store):
    """Return the permissions behind a manual run's store, or None for every other ledger."""
    if isinstance(store, Window):
        return store
    from .shared_run import Scoped

    return store.run.base if isinstance(store, Scoped) else None


def same_revision(store, key, revision):
    return store.expect(*key, revision)


def prepare(store, clock, owner, *, permit_data, routes, bulletins):
    """Operator only. Admit fresh permissions for a new run, never evidence or decisions."""
    from . import bulletin_updates, discovery, runtime

    if not isinstance(store, Window) or not owner or owner != os.environ.get("OWNER_SUB"):
        raise Hold("PERMISSION_DENIED")
    if store.ledger_id is not None:
        raise Hold("PURPOSE_DENIED")  # A pinned ledger is never initialized again.
    permit = runtime.permit_for(store, permit_data)
    if store.get("SETUP", "READY"):
        raise Hold("INVALID_PERMISSION")
    binding = dict(
        pk="SETUP",
        sk="READY",
        grant=permit.grant,
        purpose=permit.purpose,
        until=permit.until,
        limit=permit.limit,
        count=len(permit.excluded),
        extended=False,
    )
    discovery.configure(binding, routes)
    for name in bulletins:
        bulletin_updates.register(binding, name, clock.now(), checked=True, owner_approved=True)
    store.commit(
        binding,
        dict(pk="CONTROL", sk="PERMISSION", data=permit_data),
        # The server may not name the ledger yet, while another terminal has pinned it.
        extra_checks=[store.absent(*CURRENT, "ledger_id")],
    )
