"""Manual, synchronous, single attempt. Run from an authenticated operator shell."""

import argparse
import json
import os
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import boto3
from botocore.config import Config

from pjt03.entrypoints.search_once import DIAGNOSTIC, INITIAL_RESERVED, NAME, RESERVE, START, STOP


def available(db, other):
    def read(pk, sk, fields):
        return db.get_item(
            TableName="pjt03-course-operations-early",
            Key={"pk": {"S": pk}, "sk": {"S": sk}},
            ConsistentRead=True,
            ProjectionExpression=",".join("#f" + str(i) for i in range(len(fields))),
            ExpressionAttributeNames={"#f" + str(i): f for i, f in enumerate(fields)},
        ).get("Item", {})

    night = read("NIGHT", "2026-12-17", ["state"])
    if night["state"]["S"] != "DONE" or type(other) is not int or other < 0:
        raise ValueError("Check other work and the early run")
    total = read("PROBE_DAY#2026-12-17", "TOTAL", ["pk", "spent_micro_usd", "reserved_micro_usd"])
    # Conservative: subtract ALL spending, including other providers, on the pilot ledger.
    spent = (
        sum(int(total[k]["N"]) for k in ("spent_micro_usd", "reserved_micro_usd")) if total else 0
    )
    funds = 3000000 - INITIAL_RESERVED - other - spent
    if not RESERVE <= funds <= 3000000:
        raise ValueError("Insufficient available budget")
    return funds


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--other-micro-usd", type=int, required=True)
    args = parser.parse_args()
    if not START <= datetime.now(UTC) < STOP - timedelta(minutes=2):
        raise ValueError("Outside authorized window")
    session = boto3.Session(region_name="us-east-1")
    cfg = Config(
        retries={"total_max_attempts": 1},
        read_timeout=120,
        connect_timeout=5,
        ignore_configured_endpoint_urls=True,
        proxies={},
    )
    with closing(session.client("dynamodb", config=cfg)) as db:
        funds = available(db, args.other_micro_usd)
    directory = Path.home() / ".local/state/pjt03/search-once"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Keep a second interlock across infrastructure teardown. Never retry on a lost response.
    with (directory / f"{DIAGNOSTIC}.attempt").open("x") as receipt:
        receipt.write(str(RESERVE))
        receipt.flush()
        os.fsync(receipt.fileno())
    with closing(session.client("lambda", config=cfg)) as fn:
        response = fn.invoke(
            FunctionName=NAME,
            InvocationType="RequestResponse",
            Payload=json.dumps(dict(available_micro_usd=funds, diagnostic=DIAGNOSTIC)).encode(),
        )
        if response.get("FunctionError"):
            raise RuntimeError("Check the ledger. Do not retry.")
        result = json.load(response["Payload"])
    with (directory / f"{DIAGNOSTIC}.result.json").open("x") as f:
        json.dump(result, f, ensure_ascii=False)
    print({k: result.get(k) for k in ("state", "reason", "observed_calls", "tools", "micro_usd")})


if __name__ == "__main__":
    main()
