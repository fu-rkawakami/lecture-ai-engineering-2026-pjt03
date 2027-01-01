"""The owner's permanent manual run. One fixed row names the current run, whose data is isolated."""

import os
import re

from pjt03.adapters.dynamo import Store, pack
from pjt03.common.config import Hold, OperationsLedger

CURRENT = ("MANUAL#SETUP", "OWNER_RUN")


def without_end(pk, sk, row):
    """A saved row leaves out None. Put back that a manual run's permission has no end."""
    return dict(until=None) | row if row and (pk, sk) == ("SETUP", "READY") else row


def enabled():
    return os.environ.get("MANUAL_ENABLED") == "true"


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
        self.prefix = "SIM#" + run_id + "#"
        self._pending_checks: tuple[dict, ...] = ()

    def partition(self, pk):
        if pk in ("SETUP", "CONTROL"):
            return self.prefix + "OWNER_" + pk
        if pk in (CURRENT[0], self.prefix + "SETUP", self.prefix + "CONTROL"):
            return pk
        raise Hold("PURPOSE_DENIED")

    def get(self, pk, sk):
        return without_end(pk, sk, super().get(pk, sk))

    def _extra_checks(self):
        return list(self._pending_checks)

    def commit(self, *rows, extra_checks=(), **conditions):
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
    return dict(
        ConditionCheck=dict(
            TableName=store.table,
            Key=pack(dict(pk=store.partition(key[0]), sk=key[1])),
            ConditionExpression="#rev = :rev",
            ExpressionAttributeNames={"#rev": "revision"},
            ExpressionAttributeValues=pack({":rev": revision}),
        )
    )


def prepare(store, clock, owner, *, permit_data, routes, bulletins):
    """Operator only. Admit fresh permissions for a new run, never evidence or decisions."""
    from . import bulletin_updates, discovery, runtime

    if not isinstance(store, Window) or not owner or owner != os.environ.get("OWNER_SUB"):
        raise Hold("PERMISSION_DENIED")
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
    store.commit(binding, dict(pk="CONTROL", sk="PERMISSION", data=permit_data))
