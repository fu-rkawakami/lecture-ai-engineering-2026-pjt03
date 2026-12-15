"""Independent F01 deadline monitor. No article data, collector writes or model clients."""

import json
import os
import re
from datetime import datetime, timedelta

import boto3
from boto3.dynamodb.types import TypeDeserializer
from botocore.config import Config
from botocore.exceptions import ClientError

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
ACTIONS = {
    "BLOCKED": "取得停止中。拒否理由と利用許可を確認し、再審査まで停止を維持。",
    "MISSING": "起動記録なし。Schedulerと実行権を確認し、期間内の未着手分のみ再開。",
    "INCOMPLETE": "取得未完了。試行記録と待機期限を確認し、送信結果が不明なら再送しない。",
    "GAP": "欠落の疑い。対象日の観測報告と欠落記録を突き合わせる。",
    "MATERIAL": "比較用要旨の保存不足。許可と書き込み結果を確認し、取り直さない。",
    "UNVERIFIED": "監視不能。監視関数の権限と観測表を日次報告で確認。",
}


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


def notify(ddb, topic, slot, reason, sns_factory):
    """Reserve one attempt per slot/reason. An ambiguous send must be reconciled manually."""
    if not topic:
        return "DISABLED"
    key = {"pk": {"S": "WATCH#F01"}, "sk": {"S": slot_id(slot) + "#" + reason}}
    try:
        ddb.put_item(
            TableName=TABLE,
            Item={**key, "state": {"S": "RESERVED"}},
            ConditionExpression="attribute_not_exists(pk)",
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return "ALREADY_RESERVED"
        raise
    response = sns_factory().publish(
        TopicArn=topic,
        Subject="PJT03 F01 " + reason,
        Message=f"{slot.date()} 18:00 JST / F01 arXiv cs.CL / {reason}\n{ACTIONS[reason]}",
    )
    if not response.get("MessageId"):
        return "RECONCILE"
    ddb.put_item(
        TableName=TABLE,
        Item={**key, "state": {"S": "ACCEPTED"}},
        ConditionExpression="#s = :s",
        ExpressionAttributeNames={"#s": "state"},
        ExpressionAttributeValues={":s": {"S": "RESERVED"}},
    )
    return "ACCEPTED"


def examine(ddb, source, topic, slot, sns_factory):
    pk = "SRC#" + source
    key = slot_id(slot)
    try:
        reason = assess(
            slot, read(ddb, pk, "STATE"), read(ddb, pk, "RUN#" + key), read(ddb, pk, "GAP#" + key)
        )
    except Exception:
        reason = "UNVERIFIED"
    delivery = "NOT_NEEDED"
    if reason != "OK":
        try:
            delivery = notify(ddb, topic, slot, reason, sns_factory)
        except Exception:
            delivery = "RECONCILE"
    return {"slot": key, "status": reason, "notification": delivery}


def handler(event, context):
    result = {"status": "UNVERIFIED", "notification": "NOT_ATTEMPTED"}
    try:
        source = os.environ["SOURCE_ID"]
        account = context.invoked_function_arn.split(":")[4]
        topic = os.environ.get("ALERT_TOPIC", "")
        if (
            not re.fullmatch(r"rss_[a-f0-9]{20}", source)
            or not re.fullmatch(r"[0-9]{12}", account)
            or context.invoked_function_arn != f"arn:aws:lambda:{REGION}:{account}:function:{NAME}"
            or topic not in ("", f"arn:aws:sns:{REGION}:{account}:pjt03-course-observe-alerts")
            or event != {}
        ):
            raise ValueError
        slot = due(Clock().now())
        if slot is None:
            result = {"status": "OUTSIDE_WINDOW"}
        else:
            result = examine(
                boto3.client("dynamodb", region_name=REGION, config=CONFIG),
                source,
                topic,
                slot,
                lambda: boto3.client("sns", region_name=REGION, config=CONFIG),
            )
    except Exception:
        pass
    print(json.dumps(result, sort_keys=True))
    return result
