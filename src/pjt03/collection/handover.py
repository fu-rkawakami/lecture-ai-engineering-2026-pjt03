"""Carry only source-level waiting and refusal state into a fresh candidate table."""

from datetime import datetime

from botocore.exceptions import ClientError

from pjt03.adapters.dynamo import Conflict, Store, pack
from pjt03.common.clock import CANDIDATE_START, millis
from pjt03.common.config import IDENTIFIER, ConfigError, digest, encoded


def hand_over(old: Store, new: Store, source_id: str, now: datetime) -> str:
    """An operator task for a local rehearsal. No cross-table rights for the collector."""
    when = millis(now)
    if (
        old.settings.purpose != "observe"
        or new.settings.purpose != "candidate"
        or old.settings.env != "local"
        or new.settings.env != "local"
        or old.settings.fetch_enabled
        or new.settings.fetch_enabled
        or old.client is not new.client
        or old.table == new.table
        or not IDENTIFIER.fullmatch(source_id)
        or when < millis(CANDIDATE_START)
    ):
        raise ConfigError("PURPOSE_DENIED")
    pk = "SRC#" + source_id
    previous = old.get(pk, "STATE")
    destination = new.get(pk, "STATE")
    if not previous or previous.get("active_slot"):
        raise Conflict()
    transfer = digest(encoded([old.table, new.table, pk, millis(CANDIDATE_START)]))
    if "retired_at" in previous or destination:
        if previous.get("handover_id") == destination.get("handover_id") == transfer:
            return transfer
        raise Conflict()

    # Freeze the old source in the same transaction that creates the new state.
    # A competing acquire modifies the same revision and aborts both writes.
    rev = previous["revision"]
    previous.update(retired_at=when, handover_id=transfer, revision=rev + 1)
    target = dict(
        pk=pk,
        sk="STATE",
        revision=1,
        handover_id=transfer,
        transferred_at=when,
        blocked=previous["blocked"],
        next_allowed_at=previous.get("next_allowed_at", 0),
        force_unconditional=True,
    )
    if previous.get("blocked_reason"):
        target["blocked_reason"] = previous["blocked_reason"]
    actions = [
        {
            "Put": dict(
                TableName=old.table,
                Item=pack(previous),
                ConditionExpression="#rev = :rev",
                ExpressionAttributeNames={"#rev": "revision"},
                ExpressionAttributeValues=pack({":rev": rev}),
            )
        },
        {
            "Put": dict(
                TableName=new.table,
                Item=pack(target),
                ConditionExpression="attribute_not_exists(pk)",
            )
        },
    ]
    try:
        old.client.transact_write_items(TransactItems=actions)
    except ClientError as exc:
        reasons = {r.get("Code") for r in exc.response.get("CancellationReasons", [])}
        if reasons & {"TransactionConflict", "ConditionalCheckFailed"}:
            raise Conflict from None
        raise
    return transfer
