"""Explicit expiry on the local or operations ledger. Stop writers before revoking a ledger."""

from datetime import UTC, datetime

from pjt03.adapters.dynamo import Conflict, Store, pack, unpack
from pjt03.common.clock import closed, millis
from pjt03.common.config import DailyLedger, OperationsLedger, digest, encoded
from pjt03.daily import early
from pjt03.daily.approval import bind_draft, check_draft_version
from pjt03.daily.inbox import pk_for
from pjt03.editorial.selection import Hold


def _decisions(store):
    if store.settings == OperationsLedger("daily"):
        for row in store.query("DECISION", ""):
            if "reason" in row:
                yield row
        return
    # A prior partial purge may already have removed NEWS. Do not use it as
    # an index. Project only keys and revisions, never the free text.
    request = dict(
        TableName=store.table,
        ConsistentRead=True,
        Select="SPECIFIC_ATTRIBUTES",
        FilterExpression="begins_with(pk, :prefix)",
        ProjectionExpression="pk, sk, #rev",
        ExpressionAttributeNames={"#rev": "revision"},
        ExpressionAttributeValues=pack({":prefix": store.partition("DECISION#")}),
    )
    while True:
        result = store.client.scan(**request)
        for raw in result["Items"]:
            row = unpack(raw)
            row["pk"] = row["pk"].removeprefix(store.partition(""))
            yield row
        if not result.get("LastEvaluatedKey"):
            return
        request["ExclusiveStartKey"] = result["LastEvaluatedKey"]


def _purge(store, row, *, redact=False, expiry=None, expiry_attr=None):
    revision = row.get("revision")
    if type(revision) is not int or revision <= 0:
        raise Hold("STORE_CONFLICT")
    request = dict(
        TableName=store.table,
        Key=store.key(row["pk"], row["sk"]),
        ConditionExpression="#rev = :rev",
        ExpressionAttributeNames={"#rev": "revision"},
        ExpressionAttributeValues=pack({":rev": revision}),
    )
    if expiry is not None:
        request["ExpressionAttributeNames"]["#expiry"] = (
            expiry_attr if expiry_attr is not None else getattr(store, "expiry_field", "expires_at")
        )
        request["ConditionExpression"] += " AND #expiry = :expiry"
        request["ExpressionAttributeValues"].update(pack({":expiry": expiry}))
    try:
        if redact:
            # The legacy scan only projects keys and revision. Never bump an
            # already-redacted decision or count it twice on a second pass.
            request["ConditionExpression"] += " AND attribute_exists(#reason)"
            request["ExpressionAttributeNames"]["#reason"] = "reason"
            request["ExpressionAttributeValues"].update(pack({":next": revision + 1}))
            request["UpdateExpression"] = "SET #rev = :next REMOVE #reason"
        store.erase("Update" if redact else "Delete", request)
        return 1
    except Conflict:
        current = (
            Store.get(store, row["pk"], row["sk"])
            if row["pk"].startswith("READ#")
            else store.get(row["pk"], row["sk"])
        )
        if not current or (redact and "reason" not in current):
            return 0
        if current.get("revision") == revision:
            from pjt03.operations.manual import Run
            from pjt03.reader.contract import ApiError

            run = getattr(store, "run", None)
            if isinstance(run, Run):
                try:
                    run.check()
                except ApiError as exc:
                    if exc.code == "UNAVAILABLE":
                        raise
                except Hold:
                    pass
        raise Hold("STORE_CONFLICT") from None


def expire(store: Store, now: datetime, *, revoke=False) -> int:
    """Count deleted and redacted rows. A race leaves the newer revision untouched."""
    if (
        type(store.settings) not in (DailyLedger, OperationsLedger)
        or store.settings.purpose not in ("daily", "candidate", "rehearsal", "early")
        or (type(store.settings) is DailyLedger and store.settings.env != "local")
        or store.table != store.settings.table
        or type(revoke) is not bool
    ):
        raise Hold("PURPOSE_DENIED")
    at = millis(now) // 1000
    count = 0
    targets = [(pk_for(store.settings.purpose), "ITEM#"), ("CACHE", "")]
    if type(store.settings) is OperationsLedger:
        targets.append(("QA_HOLD", ""))
        if store.settings.purpose == "early":
            targets.append(("EARLY_RECOVERY", ""))
            if revoke:
                targets.extend([("CLOUD_RECOVERY", ""), ("CLOUD_NOTES", "")])
        if revoke:
            targets.extend([("QA_SCORE", ""), ("INSPECTION", "")])
    if revoke:
        targets.extend([("NEWS", ""), ("REVIEW", "")])
    for pk, prefix in targets:
        for row in store.query(pk, prefix):
            expiry = row.get("expires_at")
            if revoke:
                count += _purge(store, row)
            elif type(expiry) is int and expiry <= at:
                count += _purge(store, row, expiry=expiry)
    if not revoke and store.settings.purpose != "candidate":
        count += _clear_news(store, at)
    target = getattr(store, "target", None)
    if (
        type(target) is dict
        and target.get("readers") == "owner"
        and type(target.get("ledger")) is str
        and getattr(store, "run", None) is not None
    ):
        from pjt03.daily.read_model import read_pk

        read_news_pk = read_pk(target["ledger"], "NEWS")
        real_at = millis(store.run.clock.now()) // 1000
        # Physical query bypasses Scoped._logical hiding of already-expired rows.
        # READ#ISSUE and READ#STOP are never deleted here (even when revoke=True).
        for row in Store.query(store, read_news_pk, ""):
            if revoke:
                count += _purge(store, row)
            else:
                expiry = row.get("expires_at")
                if type(expiry) is int and expiry <= real_at:
                    count += _purge(store, row, expiry=expiry, expiry_attr="expires_at")
    if revoke:
        if store.settings.purpose == "rehearsal":
            for row in store.query(pk_for(store.settings.purpose), "RUN#"):
                if "paper_ids" in row:
                    row.pop("paper_ids")
                    store.commit(row)
                    count += 1
        for row in _decisions(store):
            count += _purge(store, row, redact=True)
    return count


def expire_news(store, now):
    """Only query and redact NEWS. Morning role has no permission to scan or delete."""
    if (
        type(store.settings) is not OperationsLedger
        or store.settings.purpose != "daily"
        or store.table != store.settings.table
    ):
        raise Hold("PURPOSE_DENIED")
    return _clear_news(store, millis(now) // 1000)


def _can_extend(store, row, limit):
    """Recheck the live grant through the extended purge, including a withdrawn feed."""
    from pjt03.operations.releases import allowed

    if store.settings.purpose != "early":
        return False
    binding = store.get("SETUP", "READY")
    if (
        binding.get("purpose") != "early"
        or binding.get("grant") != row["grant"]
        or closed(datetime.fromtimestamp(limit, UTC), binding.get("until", 0))
        or "revoked" in binding
        or "paused" in binding
    ):
        return False
    if "release" not in row:
        return True
    return allowed(binding, row["release"]["rights"], datetime.fromtimestamp(limit, UTC))


def _clear_news(store, at):
    count = 0
    # The viewer only needs the signed, reviewed output. Clear the evidence at
    # the end of review, even if an unapproved article never got a listing.
    for row in store.query("NEWS", ""):
        if "review_until" in row and row["review_until"] <= at and row["evidence"].get("facts"):
            limit = early.carry_deadline(row)
            if limit and at < limit and _can_extend(store, row, limit):
                if "previous" in row or "rewrite_note" in row:
                    # Cleanup advances the revision. Never endorse an invalid draft
                    # or keep its expired text just because validation failed.
                    try:
                        valid = check_draft_version(row)
                    except Hold:
                        valid = False
                    row.pop("previous", None)
                    row.pop("rewrite_note", None)
                    if valid:
                        bind_draft(row)
                    store.commit(row)
                continue
            redact_evidence(row)
            if row.get("state") in ("READY", "RECHECK", "REWRITE", "HELD"):
                row.update(state="REJECTED", expired=True)
            store.commit(row)
            count += 1
    return count


def redact_evidence(row):
    """Remove source text while preserving the binding for a signed edition."""
    row["retired_hash"] = digest(
        encoded([row["evidence"]["original_title"], row["evidence"]["facts"]])
    )
    row["evidence"].update(facts=[], original_title="審査期限終了")
    row.pop("lead_facts_binding", None)
    row.pop("discovery_source_ids", None)
    row.pop("rewrite_note", None)
    row.pop("previous", None)
