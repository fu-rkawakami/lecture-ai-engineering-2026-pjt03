"""One-time, operator-only F01 handoff and export. Never bundled with either collector."""

import argparse
import json
import os
from contextlib import closing
from datetime import timedelta

import boto3

from pjt03.adapters.aws import short_request_config
from pjt03.adapters.dynamo import Store
from pjt03.common.clock import CANDIDATE_START, Clock
from pjt03.common.config import Hold, Settings
from pjt03.daily.__main__ import _read, _write
from pjt03.daily.export import candidate_input
from pjt03.daily.inbox import PK
from pjt03.daily.policy import read_permit
from pjt03.daily.recovery import resolve
from pjt03.daily.scope import coverage, setup
from pjt03.entrypoints import candidate, cleanup_materials, report

OBSERVATION = Settings("course", "observe", None, False)
# Wait out the last possible 13-minute lease. No clock flag on this command.
EARLIEST = CANDIDATE_START + timedelta(minutes=13)


def initialize(old, new, source, permit, records, now):
    if (
        not EARLIEST <= now < candidate.CLOSE
        or old.settings != OBSERVATION
        or old.table != OBSERVATION.table
        or new.settings != candidate.SETTINGS
        or new.table != candidate.SETTINGS.table
        or old.client is not new.client
        or permit.purpose != "candidate"
        or permit.extended
        or not isinstance(records, dict)
        or "compare" not in records
    ):
        raise Hold("PURPOSE_DENIED")
    # setup verifies the sealed comparison and recomputes exclusion hashes from the URLs.
    binding = setup(permit, records, now)
    binding["comparison_hash"] = records["compare"]["sha256"]
    row = old.get("SRC#" + source.source_id, "STATE")
    if (
        row.get("blocked") is not False
        or row.get("active_slot")
        or "retired_at" in row
        or type(row.get("next_allowed_at")) is not int
        or row["next_allowed_at"] < 0
    ):
        raise Hold("SOURCE_NOT_READY")
    state = dict(pk=PK, sk="STATE", next_allowed_at=row["next_allowed_at"])
    # Neither item may already exist. A duplicate initialization never clears a prior stop.
    new.commit(state, binding)
    return dict(state="INITIALIZED", grant=permit.grant, count=binding["count"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account-id", required=True)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("init", "status", "export", "stop", "resume"):
        sub = commands.add_parser(action)
        if action != "stop":
            sub.add_argument("--policy", required=True)
        if action == "init":
            sub.add_argument("--records", required=True)
            sub.add_argument("--manifest", required=True)
        if action == "export":
            sub.add_argument("--out", required=True)
        if action == "resume":
            sub.add_argument("--receipt", required=True)
    args = parser.parse_args(argv)
    clock = Clock()
    account, profile = report._validate_aws_inputs(args.account_id, candidate.REGION, os.environ)
    config = short_request_config()
    session = boto3.session.Session(profile_name=profile, region_name=candidate.REGION)
    report._verify_sts_account(session, config, account)
    with closing(
        session.client(
            "dynamodb", region_name=candidate.REGION, endpoint_url=candidate.ENDPOINT, config=config
        )
    ) as client:
        store = Store(client, candidate.SETTINGS)
        if args.action == "stop":
            row = store.get("SETUP", "READY")
            if row.get("purpose") != "candidate":
                raise Hold("NOT_INITIALIZED")
            if "revoked" not in row:
                store.commit(dict(row, revoked=True))
            return dict(state="REVOKED")
        permit = read_permit(args.policy, "candidate")
        if permit.extended:
            raise Hold("PURPOSE_DENIED")
        if args.action == "init":
            source, _, _ = report._load_manifest(args.manifest)
            cleanup_materials._verify_schedule(session, account)
            return initialize(
                Store(client, OBSERVATION), store, source, permit, _read(args.records), clock.now()
            )
        now = clock.now()
        candidate.active(store, permit.grant, now)
        permit.check(now)
        if args.action == "status":
            row = store.get(PK, "STATE")
            return dict(
                coverage=coverage(store, permit, now),
                source={
                    k: row.get(k)
                    for k in (
                        "revision",
                        "blocked",
                        "blocked_reason",
                        "lease_until",
                        "next_allowed_at",
                    )
                },
            )
        if args.action == "resume":
            return resolve(store, now, _read(args.receipt), course_grant=permit.grant)
        if now < candidate.CLOSE:
            raise Hold("EXPORT_TOO_EARLY")
        data = candidate_input(store, permit, now)
        permit.check(clock.now())
        candidate.active(store, permit.grant, clock.now())
        _write(args.out, data)
        return dict(candidates=len(data["candidates"]), complete=data["coverage"]["complete"])


if __name__ == "__main__":
    try:
        print(json.dumps(main(), sort_keys=True))
    except Exception:
        raise SystemExit("CANDIDATE_ADMIN_CHECK_REQUIRED") from None
