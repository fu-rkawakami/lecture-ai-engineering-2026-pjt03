"""Independent F01 deadline monitor. No article data, collector writes or model clients."""

import json
import os
import re
from datetime import datetime, timedelta

import boto3
from boto3.dynamodb.types import TypeDeserializer
from botocore.config import Config

from pjt03.common.clock import CANDIDATE_START, JST, OBSERVE_START, Clock, slot_id, utc

NAME = "pjt03-course-observe-watch"
TABLE = "pjt03-course-observe"
REGION = "us-east-1"
CONFIG = Config(
    retries={"total_max_attempts": 1},
    connect_timeout=2,
    read_timeout=4,
    proxies={},
    ignore_configured_endpoint_urls=True,
)
END = CANDIDATE_START + timedelta(hours=7, minutes=30)
FIELDS = (
    "blocked",
    "last_success_slot",
    "unobserved_since",
    "status",
    "reason",
    "issue_state",
    "counts",
    "next_item",
    "material_saved",
    "material_unavailable",
)


def due(now: datetime) -> datetime | None:
    at = utc(now).astimezone(JST)
    if not OBSERVE_START <= at < END:
        return None
    slot = at.replace(hour=18, minute=0, second=0, microsecond=0)
    if at < slot + timedelta(minutes=15):
        slot -= timedelta(days=1)
    return slot if slot >= OBSERVE_START else None


def assess(slot, state, run, gap):
    if state.get("blocked"):
        return "BLOCKED"
    if not run:
        return "MISSING"
    if run.get("status") != "DONE":
        return "INCOMPLETE"
    if (state.get("last_success_slot") or "") < slot_id(slot):
        return "UNVERIFIED"
    if (
        "unobserved_since" in state
        or run.get("counts", {}).get("held", 0)
        or gap.get("status") == "OPEN"
        or (
            "GAP_SUSPECTED" in (run.get("issue_state"), run.get("reason"))
            and gap.get("status") != "RESOLVED"
        )
    ):
        return "GAP"
    # Dec 14 was metadata only. A 304 or an empty issue has no new material to save.
    if (
        slot.date() > OBSERVE_START.date()
        and run.get("next_item", 0) > 0
        and (run.get("material_saved") != run["next_item"] or run.get("material_unavailable") != 0)
    ):
        return "MATERIAL"
    return "OK"


def read(ddb, pk, sk):
    names = {f"#n{i}": name for i, name in enumerate(FIELDS)}
    row = ddb.get_item(
        TableName=TABLE,
        Key={"pk": {"S": pk}, "sk": {"S": sk}},
        ConsistentRead=True,
        ProjectionExpression=", ".join(names),
        ExpressionAttributeNames=names,
    ).get("Item", {})
    return {k: TypeDeserializer().deserialize(v) for k, v in row.items()}


def handler(event, context):
    result = {"status": "UNVERIFIED"}
    try:
        source = os.environ["SOURCE_ID"]
        account = context.invoked_function_arn.split(":")[4]
        if (
            not re.fullmatch(r"rss_[a-f0-9]{20}", source)
            or not re.fullmatch(r"[0-9]{12}", account)
            or context.invoked_function_arn != f"arn:aws:lambda:{REGION}:{account}:function:{NAME}"
            or event != {}
        ):
            raise ValueError
        slot = due(Clock().now())
        if slot is None:
            result["status"] = "OUTSIDE_WINDOW"
        else:
            key = result["slot"] = slot_id(slot)
            pk = "SRC#" + source
            ddb = boto3.client("dynamodb", region_name=REGION, config=CONFIG)
            result["status"] = assess(
                slot,
                read(ddb, pk, "STATE"),
                read(ddb, pk, "RUN#" + key),
                read(ddb, pk, "GAP#" + key),
            )
    except Exception:
        # Keep the slot when known. An SDK exception may contain private data.
        result["status"] = "UNVERIFIED"
    print(json.dumps(result, sort_keys=True))
    return result
