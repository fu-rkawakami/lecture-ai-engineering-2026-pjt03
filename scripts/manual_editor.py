"""Invoke the private editor for an explicitly approved, already collected issue."""

import json
import secrets
from contextlib import closing
from datetime import datetime

from botocore.config import Config

from pjt03.common.clock import JST, utc
from pjt03.common.config import Hold, digest
from pjt03.operations.owner_window import SEND_KEY
from pjt03.operations.shared_io import SEND_MARGIN
from pjt03.operations.shared_run import session

FUNCTION = "pjt03-course-operations-editor"


def invoke(aws, run, *, send_until: datetime, code_sha256: str):
    """The operator supplies the checked run and build. A lost reply is never retried."""
    owner_revision = run.check()["revision"]
    store, clock, permit = session(run)
    now = run.clock.now()
    end = utc(send_until).replace(microsecond=0)
    if end <= now + SEND_MARGIN or end.astimezone(JST).date() != now.astimezone(JST).date():
        raise Hold("WINDOW_CLOSED")
    store.check_openai_stops(clock.now())
    permit.check(clock.now())
    config = Config(
        retries={"total_max_attempts": 1},
        ignore_configured_endpoint_urls=True,
        proxies={},
        tcp_keepalive=True,
        connect_timeout=5,
        read_timeout=920,
    )
    with closing(aws.client("lambda", region_name="us-east-1", config=config)) as client:
        fn = client.get_function_configuration(FunctionName=FUNCTION)
        env = fn.get("Environment", {})
        if (
            fn["CodeSha256"] != code_sha256
            or fn["Handler"] != "bootstrap.editor"
            or fn["State"] != "Active"
            or fn["LastUpdateStatus"] != "Successful"
            or "Error" in env
            or not env.get("Variables")
            or env["Variables"].get("EDITORIAL_LEDGER_ID") != run.base.ledger_id
        ):
            raise Hold("REVISION_MISMATCH")
        # Only a hash is stored. A later authorization invalidates the previous token.
        previous = run.base.get(*SEND_KEY)
        token = secrets.token_hex(32)
        stamp = int(end.timestamp())
        run.base.commit(
            dict(
                pk=SEND_KEY[0],
                sk=SEND_KEY[1],
                revision=previous.get("revision", 0),
                token_hash=digest(token.encode()),
                run_id=run.marker["run_id"],
                owner_revision=owner_revision,
                marker_revision=run.marker["revision"],
                manual_now=run.marker["manual_now"],
                send_until=stamp,
                expires_at=stamp,
            ),
            extra_checks=(run.unchanged(),),
            active_grant=permit.grant,
            setup_revision=owner_revision,
        )
        reply = client.invoke(
            FunctionName=FUNCTION,
            InvocationType="RequestResponse",
            Payload=json.dumps({"token": token}).encode(),
        )
        if reply.get("FunctionError") or reply["StatusCode"] != 200:
            raise Hold("OUTCOME_UNKNOWN")
        return json.load(reply["Payload"])
