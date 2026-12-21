"""Operator-only 8/10 → 20/25 search approval. No search, replay or stop reset."""

import re

from pjt03.common.clock import millis
from pjt03.common.config import Hold, OperationsLedger, digest, encoded
from pjt03.discovery.search import MAX_SEARCH_ACTIONS, REQUESTED_ACTIONS, SearchPolicy


def upgrade_search(store, now, *, grant, revision, evidence):
    """Require a fresh operator decision hash and the exact setup revision."""
    if (
        type(store.settings) is not OperationsLedger
        or store.settings.purpose not in ("early", "daily")
        or store.table != OperationsLedger.table
        or not isinstance(grant, str)
        or not grant
        or type(revision) is not int
        or not isinstance(evidence, str)
        or not re.fullmatch("[0-9a-f]{64}", evidence)
        or (REQUESTED_ACTIONS, MAX_SEARCH_ACTIONS) != (20, 25)
    ):
        raise Hold("INVALID_RECEIPT")
    row = store.get("SETUP", "READY")
    if row.get("revision") != revision:
        raise Hold("REVISION_MISMATCH")
    plan = row.get("discovery_plan")
    at = millis(now)
    if (
        row.get("grant") != grant
        or row.get("purpose") != store.settings.purpose
        or "revoked" in row
        or "paused" in row
        or type(plan) is not dict
        or type(plan.get("routes")) is not list
        or "web_search" not in plan["routes"]
        or plan.get("metadata") is not True
        or plan.get("search_bounds_verified") is not True
        or type(plan.get("until")) is not int
        or type(row.get("until")) is not int
        or not at < plan["until"] <= row["until"]
    ):
        raise Hold("PERMISSION_CHANGED")
    policy = SearchPolicy(131072, plan["until"], True)
    if row.get("web_search") != policy.legacy_fingerprint:
        raise Hold("PERMISSION_CHANGED")
    receipt = dict(
        pk="RESOLUTION",
        sk=digest(encoded(["upgrade_search", evidence])),
        action="upgrade_search",
        revision_before=revision,
        at=at,
        evidence=evidence,
        previous=row["web_search"],
        current=policy.fingerprint,
        requested_actions=REQUESTED_ACTIONS,
        action_cap=MAX_SEARCH_ACTIONS,
    )
    # Store.commit conditions both writes on the original revision or nonexistence.
    row["web_search"] = policy.fingerprint
    store.commit(row, receipt)
