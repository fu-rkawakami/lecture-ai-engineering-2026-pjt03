"""Inspect only the daily READY marker. No grants, mutations or outgoing messages."""

import json
import os
import re
from contextlib import closing
from datetime import UTC, datetime, timedelta

TABLE = "pjt03-course-operations-early"
KEY = {"pk": {"S": "DAILY#SETUP"}, "sk": {"S": "READY"}}
FIELDS = ("pk", "sk", "purpose", "grant", "until", "paused", "revoked")


def read_ready():
    import boto3
    from botocore.config import Config

    config = Config(connect_timeout=2, read_timeout=3, retries={"total_max_attempts": 1})
    names = {f"#f{i}": field for i, field in enumerate(FIELDS)}
    with closing(boto3.client("dynamodb", region_name="us-east-1", config=config)) as db:
        return db.get_item(
            TableName=TABLE,
            Key=KEY,
            ConsistentRead=True,
            ProjectionExpression=", ".join(names),
            ExpressionAttributeNames=names,
        ).get("Item", {})


def inspect(row, until):
    if not row:
        return "MISSING"
    if "revoked" in row:
        return "REVOKED"
    if "paused" in row:
        return "PAUSED"
    if (
        row.keys() != set(FIELDS[:5])
        or any(row[key] != value for key, value in KEY.items())
        or row["purpose"] != {"S": "daily"}
        or row["grant"].keys() != {"S"}
        or not re.fullmatch("[0-9a-f]{64}", row["grant"]["S"])
    ):
        return "INVALID"
    if row["until"] != {"N": str(int(until.timestamp()) * 1000)}:
        return "DEADLINE_MISMATCH"
    return "READY_MATCH"


def now():
    return datetime.now(UTC)


def handler(event, context):
    result = {"check": "daily_preflight"}
    try:
        account = os.environ["ACCOUNT_ID"]
        arn = f"arn:aws:lambda:us-east-1:{account}:function:pjt03-course-operations-preflight"
        if (
            context.invoked_function_arn != arn
            or os.environ["TABLE"] != TABLE
            or set(event) != {"scheduled_at"}
        ):
            raise ValueError
        slot = datetime.fromisoformat(event["scheduled_at"])
        until = datetime.fromisoformat(os.environ["UNTIL"])
        slots = json.loads(os.environ["SLOTS"])
        if (
            slot.utcoffset() != timedelta()
            or slot.second
            or slot.microsecond
            or until.utcoffset() != timedelta()
            or until.second
            or until.microsecond
            or slot + timedelta(minutes=3) >= until
            or not isinstance(slots, list)
            or slot.strftime("%Y-%m-%dT%H:%M:00Z") not in slots
        ):
            raise ValueError
        result["scheduled_at"] = slot.isoformat()
        if not slot <= now() < slot + timedelta(minutes=3):
            raise ValueError
        reason = inspect(read_ready(), until)
        if not slot <= now() < slot + timedelta(minutes=3):
            raise ValueError
    except Exception:
        reason = "UNVERIFIED"
    result["reason"] = reason
    print(json.dumps(result, sort_keys=True))
    if reason != "READY_MATCH":
        raise RuntimeError("DAILY_PREFLIGHT_FAILED") from None
    return result
