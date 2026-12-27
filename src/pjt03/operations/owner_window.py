"""Explicit, one-run owner access. No change to the scheduled ledger or its deadline."""

import os
import re

from pjt03.adapters.dynamo import Store
from pjt03.common.clock import millis
from pjt03.common.config import Hold, OperationsLedger
from pjt03.daily.policy import OWNER_STOP


class Window(Store):
    def __init__(self, store):
        super().__init__(store.client, store.settings)
        self.run_id = os.environ.get("OWNER_WINDOW_ID", "")
        if (
            type(store) is not Store
            or store.table != self.table
            or store.settings != OperationsLedger("early")
            or not re.fullmatch("[a-f0-9]{32}", self.run_id)
        ):
            raise Hold("PURPOSE_DENIED")
        self.prefix = "SIM#" + self.run_id + "#"

    def partition(self, pk):
        if pk in ("SETUP", "CONTROL"):
            return self.prefix + "OWNER_" + pk
        if pk in (self.prefix + "SETUP", self.prefix + "CONTROL"):
            return pk
        raise Hold("PURPOSE_DENIED")

    def commit(self, *rows, **conditions):
        for row in rows:
            row["expires_at"] = int(OWNER_STOP.timestamp())
        super().commit(*rows, **conditions)


def window(store):
    if isinstance(store, Window):
        return store
    from .shared_run import Scoped

    if isinstance(store, Scoped) and isinstance(store.run.base, Window):
        return store.run.base
    return None


def deadline_for(store, normal):
    return millis(OWNER_STOP) if window(store) else normal


def prepare(store, clock, owner, *, permit_data, routes, bulletins):
    """Operator only. Admit fresh permissions, never import evidence or decisions."""
    from . import bulletin_updates, discovery, runtime

    if not isinstance(store, Window) or not owner or owner != os.environ.get("OWNER_SUB"):
        raise Hold("PERMISSION_DENIED")
    now = clock.now()
    permit = runtime.permit_for(store, permit_data)
    if millis(now) >= permit.until or store.get("SETUP", "READY"):
        raise Hold("INVALID_PERMISSION")
    binding = dict(
        pk="SETUP",
        sk="READY",
        grant=permit.grant,
        purpose=permit.purpose,
        until=permit.until,
        limit=permit.limit,
        owner_window=True,
        count=len(permit.excluded),
        extended=False,
    )
    discovery.configure(binding, routes)
    for name in bulletins:
        bulletin_updates.register(binding, name, now, checked=True, owner_approved=True)
    store.commit(binding, dict(pk="CONTROL", sk="PERMISSION", data=permit_data))
