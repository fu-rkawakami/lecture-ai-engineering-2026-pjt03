"""Read the latest F01 aggregate and the owner sandbox's scheduled receipts only."""

import argparse
import json
import re
from contextlib import closing

import boto3

from pjt03.adapters.aws import short_request_config
from pjt03.adapters.dynamo import Store
from pjt03.common.clock import Clock, slot_id
from pjt03.entrypoints.journal import Sandbox
from pjt03.entrypoints.journal_runs import summary
from pjt03.entrypoints.observation_watch import NAME, REGION, assess, due, read
from pjt03.entrypoints.report import _verify_sts_account


def observation(ddb, source, now):
    if not re.fullmatch(r"rss_[a-f0-9]{20}", source):
        raise ValueError
    slot = due(now)
    if slot is None:
        return {"status": "OUTSIDE_WINDOW"}
    key = slot_id(slot)
    pk = "SRC#" + source
    run = read(ddb, pk, "RUN#" + key)
    state = assess(slot, read(ddb, pk, "STATE"), run, read(ddb, pk, "GAP#" + key))
    result = dict(status=state, day=slot.date().isoformat())
    for name in ("received", "held"):
        count = run.get("counts", {}).get(name)
        if count is not None:
            result[name] = int(count)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account-id", required=True)
    args = parser.parse_args()
    try:
        session = boto3.Session(region_name=REGION)
        config = short_request_config()
        _verify_sts_account(session, config, args.account_id)
        now = Clock().now()
        with closing(session.client("dynamodb", config=config)) as ddb:
            demo = summary(Store(ddb, Sandbox()), now)
            try:
                with closing(session.client("lambda", config=config)) as client:
                    env = client.get_function_configuration(FunctionName=NAME)["Environment"][
                        "Variables"
                    ]
                    observed = observation(ddb, env["SOURCE_ID"], now)
            except Exception:
                observed = {"status": "UNVERIFIED"}
        print(json.dumps(dict(observation=observed, owner=demo), indent=2))
    except Exception:
        raise SystemExit("JOURNAL_REPORT_UNAVAILABLE") from None


if __name__ == "__main__":
    main()
