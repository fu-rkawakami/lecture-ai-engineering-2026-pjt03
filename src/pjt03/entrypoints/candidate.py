"""F01 metadata-only worker for the fixed, unextended evaluation window."""

import json
import os
import re
from contextlib import closing
from datetime import timedelta

import boto3
from botocore.config import Config

from pjt03.adapters.dynamo import Store
from pjt03.common.clock import CANDIDATE_END, CANDIDATE_START, JST, Clock, millis
from pjt03.common.config import Settings
from pjt03.daily.harvest import HarvestError
from pjt03.daily.inbox import PK, collect
from pjt03.daily.window import collection_window

SETTINGS = Settings("course", "candidate", None, True)
REGION = "us-east-1"
ENDPOINT = "https://dynamodb.us-east-1.amazonaws.com"
CLOSE = CANDIDATE_END + timedelta(hours=1)
REASONS = {
    "WINDOW_CLOSED",
    "PERMISSION_CHANGED",
    "PURPOSE_DENIED",
    "WAITING",
    "LEASE_BUSY",
    "STORE_CONFLICT",
    "STORE_UNAVAILABLE",
    "LEASE_LOST",
    "FETCH_REFUSED",
    "FETCH_CONFIG_ERROR",
    "TEMPORARY_FAILURE",
    "INVALID_FEED",
    "OUTCOME_UNKNOWN",
    "RECOVERY_UNAVAILABLE",
}


def active(store, grant, now):
    row = store.get("SETUP", "READY")
    if (
        row.get("purpose") != "candidate"
        or row.get("grant") != grant
        or row.get("extended") is not False
        or row.get("limit") != 0
        or "revoked" in row
        or millis(now) >= row.get("until", 0)
        or not row.get("exclusion_hash")
        or not row.get("comparison_hash")
    ):
        raise HarvestError("PERMISSION_CHANGED", block=True)


def collect_once(store, grant, clock):
    if (
        store.settings != SETTINGS
        or store.table != SETTINGS.table
        or not re.fullmatch("[0-9a-f]{64}", grant)
    ):
        raise HarvestError("PURPOSE_DENIED")
    now = clock.now().astimezone(JST)
    window = collection_window(now, "candidate", False)

    def verify():
        at = clock.now()
        if millis(at) >= window.deadline_ms:
            raise HarvestError("WINDOW_CLOSED")
        active(store, grant, at)

    verify()
    collect(store, now, purpose="candidate", grant=grant, revalidate=verify)
    run = store.get(PK, "RUN#" + window.day)
    if run.get("status") != "DONE" or run.get("grant") != grant:
        raise HarvestError("RECOVERY_UNAVAILABLE")
    return dict(
        state="PARTIAL" if run["held"] else "DONE",
        day=window.day,
        received=run["count"],
        held=run["held"],
    )


def dispatch(event, context):
    account = os.environ["COURSE_ACCOUNT"]
    if (
        event != {}
        or not re.fullmatch("[0-9]{12}", account)
        or context.invoked_function_arn
        != f"arn:aws:lambda:{REGION}:{account}:function:{SETTINGS.table}"
        or os.environ.get("AWS_REGION") != REGION
    ):
        raise HarvestError("PURPOSE_DENIED")
    grant = os.environ.get("CANDIDATE_GRANT", "")
    if os.environ.get("FETCH_ENABLED") != "true":
        return dict(state="DISABLED")
    clock = Clock()
    at = clock.now().astimezone(JST)
    if not CANDIDATE_START <= at < CLOSE or (at < CANDIDATE_END and at.hour < 18) or at.minute % 15:
        return dict(state="IDLE")
    config = Config(
        retries={"total_max_attempts": 1},
        proxies={},
        connect_timeout=2,
        read_timeout=5,
        ignore_configured_endpoint_urls=True,
    )
    with closing(
        boto3.client("dynamodb", region_name=REGION, endpoint_url=ENDPOINT, config=config)
    ) as client:
        return collect_once(Store(client, SETTINGS), grant, clock)


def handler(event, context):
    try:
        result = dispatch(event, context)
    except HarvestError as exc:
        reason = exc.reason if exc.reason in REASONS else "UNEXPECTED"
        result = dict(state="CHECK", reason=reason)
    except Exception:
        result = dict(state="CHECK", reason="UNEXPECTED")
    print(json.dumps(result, sort_keys=True))
    return result
