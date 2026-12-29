"""Cloud policy is an explicit grant in the dedicated table, never a local file."""

import os
import re
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime

import boto3
from botocore.config import Config

from pjt03.adapters.dynamo import Store
from pjt03.common.clock import millis, utc
from pjt03.common.config import OperationsLedger, digest, encoded
from pjt03.daily import early
from pjt03.daily.inbox import pk_for
from pjt03.daily.policy import OWNER_STOP, Permit, parse_permit
from pjt03.daily.scope import initial_binding
from pjt03.editorial.selection import Hold, exact
from pjt03.operations.owner_window import deadline_for, window


def client(service):
    return boto3.client(
        service,
        region_name="us-east-1",
        config=Config(
            retries={"total_max_attempts": 1},
            proxies={},
            ignore_configured_endpoint_urls=True,
            connect_timeout=2,
            read_timeout=6,
        ),
    )


def ledger():
    purpose = os.environ["PURPOSE"]
    if purpose not in ("daily", "early"):
        raise Hold("PURPOSE_DENIED")
    settings = OperationsLedger(purpose)
    if os.environ["TABLE"] != settings.table:
        raise Hold("PURPOSE_DENIED")
    return settings


def deadline():
    settings = ledger()
    until = millis(datetime.fromisoformat(os.environ["UNTIL"]))
    return min(until, millis(early.STOP)) if settings.purpose == "early" else until


def live():
    return os.environ.get("LIVE_ENABLED") == "true"


def credential(provider):
    from pjt03.common.rehearsal import rehearsal

    if io := rehearsal.get():
        io.check()
        io.check_send()
        if not io.inputs or not io.inputs.send:
            raise Hold("PERMISSION_DENIED")
        return "isolated-transport"

    if not live():
        raise Hold("PERMISSION_DENIED")
    if provider == "search":
        arn = os.environ.get("SEARCH_SECRET_ARN", "")
        if (
            ledger().purpose not in ("daily", "early")
            or not re.fullmatch(
                r"arn:aws:secretsmanager:us-east-1:[0-9]{12}:secret:pjt03-course-editorial/search-api-key-[a-zA-Z0-9]{6}",
                arn,
            )
            or arn in (os.environ.get("OPENAI_SECRET_ARN"), os.environ.get("GEMINI_SECRET_ARN"))
        ):
            raise Hold("MISSING_KEY")
    else:
        arn = os.environ[{"openai": "OPENAI_SECRET_ARN", "google": "GEMINI_SECRET_ARN"}[provider]]
    with closing(client("secretsmanager")) as sm:
        value = sm.get_secret_value(SecretId=arn, VersionStage="AWSCURRENT")["SecretString"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]{24,512}", value) or value.startswith("sk-") != (
        provider in ("openai", "search")
    ):
        raise Hold("MISSING_KEY")
    return value


@dataclass(frozen=True, kw_only=True)
class CloudPermit(Permit):
    store: Store

    def check(self, now, expected=None):
        row = self.store.get("SETUP", "READY")
        if (
            millis(now) >= min(self.until, deadline_for(self.store, deadline()))
            or expected not in (None, self.grant)
            or row.get("grant") != self.grant
            or row.get("purpose") != self.purpose
            or self.store.settings != ledger()
            or "paused" in row
            or "revoked" in row
        ):
            raise Hold("PERMISSION_CHANGED")

    def check_session(self, now, session_until: datetime, expected=None):
        """Verify an owner Window session against its validated UTC session deadline."""
        row = self.store.get("SETUP", "READY")
        control = self.store.get("CONTROL", "PERMISSION")
        if (
            window(self.store) is None
            or utc(now) >= utc(session_until)
            or expected not in (None, self.grant)
            or row.get("grant") != self.grant
            or row.get("purpose") != self.purpose
            or row.get("owner_window") is not True
            or row.get("until") != millis(OWNER_STOP)
            or self.store.settings != ledger()
            or "paused" in row
            or "revoked" in row
        ):
            raise Hold("PERMISSION_CHANGED")
        current = permit_for(self.store, control.get("data"))
        if current.grant != self.grant or current.until != self.until:
            raise Hold("PERMISSION_CHANGED")


def permit_for(store, data):
    if (
        type(store.settings) is not OperationsLedger
        or store.settings != ledger()
        or store.table != store.settings.table
    ):
        raise Hold("PURPOSE_DENIED")
    if not isinstance(data, dict) or len(encoded(data)) > 340_000:
        raise Hold("INVALID_PERMISSION")
    permit = parse_permit(data, store.settings.purpose, owner_window=window(store) is not None)
    if permit.until > deadline_for(store, deadline()):
        raise Hold("INVALID_PERMISSION")
    return CloudPermit(**vars(permit), store=store)


def active(store, now):
    permit = permit_for(store, store.get("CONTROL", "PERMISSION")["data"])
    permit.check(now)
    return permit


def install(store, now, body):
    exact(body, "permit prior exclusions" + (" discovery" if "discovery" in body else ""))
    if store.get("SETUP", "READY"):
        raise Hold("ALREADY_INITIALIZED")
    data = body["permit"]
    permit = permit_for(store, data)
    if millis(now) >= permit.until:
        raise Hold("INVALID_PERMISSION")
    prior = exact(body["prior"], "blocked active next_allowed_at retry_at")
    if (
        prior["active"] is not False
        or prior["blocked"] is not False
        or any(type(prior[k]) is not int or prior[k] < 0 for k in ("next_allowed_at", "retry_at"))
    ):
        raise Hold("INVALID_PRIOR")
    binding = initial_binding(permit, body["exclusions"])
    if "discovery" in body:
        from pjt03.operations.discovery import configure

        configure(binding, body["discovery"])
    binding["paused"] = True
    store.commit(
        binding,
        dict(pk="CONTROL", sk="PERMISSION", data=data),
        dict(
            pk=pk_for(permit.purpose),
            sk="STATE",
            next_allowed_at=max(prior["next_allowed_at"], prior["retry_at"]),
        ),
    )


def toggle(store, now, body):
    exact(body, "revision enabled")
    row = store.get("SETUP", "READY")
    if (
        type(body["revision"]) is not int
        or body["revision"] != row.get("revision")
        or type(body["enabled"]) is not bool
        or "revoked" in row
    ):
        raise Hold("REVISION_MISMATCH")
    if body["enabled"]:
        data = store.get("CONTROL", "PERMISSION")["data"]
        if (
            not live()
            or millis(now) >= min(deadline(), row["until"])
            or digest(encoded(data)) != row["grant"]
        ):
            raise Hold("PERMISSION_DENIED")
        row.pop("paused", None)
    else:
        row["paused"] = True
    store.commit(
        row,
        dict(pk="CONTROL", sk=f"AUDIT#{row['revision']}", enabled=body["enabled"], at=millis(now)),
    )
