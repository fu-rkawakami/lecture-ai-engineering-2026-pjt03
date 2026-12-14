"""Offline-testable operator CLI to count or clean up course observe materials."""

import argparse
import contextlib
import hmac
import json
import logging
import os
import re
import stat
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, NoReturn, TextIO

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from pjt03.collection.materials import (
    CAPTURE_END,
    COMPARE_START,
    COURSE_POLICY,
    MATERIAL_EXPIRES_AT,
)
from pjt03.common.clock import JST, Clock, millis, utc

COURSE_REGION = "us-east-1"
STS_ENDPOINT = f"https://sts.{COURSE_REGION}.amazonaws.com"
DDB_ENDPOINT = f"https://dynamodb.{COURSE_REGION}.amazonaws.com"
MATERIALS_TABLE = "pjt03-course-observe-materials"
TARGET_POLICY_ID = COURSE_POLICY
PK_PREFIX = "ITEM#"
SK_PREFIX = "INPUT#"
SCHEDULE_GROUP = "pjt03-course-observe"
SCHEDULE_NAME = "pjt03-course-observe-collect"
SCHEDULER_ENDPOINT = f"https://scheduler.{COURSE_REGION}.amazonaws.com"
RECORD_LIMIT = 4096
RECORD_FIELDS = {"account_id", "policy_id", "started_at", "completed_at", "reconciled"}
TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:Z|\+09:00)")
REASONS = ("expired", "revoked", "completed")
ACCOUNT_ID_RE = re.compile(r"[0-9]{12}", re.ASCII)

PROJECTION_EXPRESSION = "#pk, #sk, #policy_id, #ttl, #expires_at"
PROJECTION_NAMES = {
    "#pk": "pk",
    "#sk": "sk",
    "#policy_id": "policy_id",
    "#ttl": "ttl",
    "#expires_at": "expires_at",
}
DELETE_CONDITION = "#policy_id = :policy_id AND #expires_at = :expires_at AND #ttl = :ttl"
DELETE_NAMES = {
    "#policy_id": "policy_id",
    "#expires_at": "expires_at",
    "#ttl": "ttl",
}

_logger = logging.getLogger(__name__)
_logger.addHandler(logging.NullHandler())
_logger.propagate = False


class _OpError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class _MaterialRow:
    pk: str
    sk: str
    policy_id: str
    expires_at_ms: int
    expires_at_raw: str
    ttl_s: int
    ttl_raw: str


@dataclass(frozen=True)
class _ScanSummary:
    scanned: int
    matched: int
    eligible_rows: tuple[_MaterialRow, ...]
    unknown: int

    @property
    def eligible(self) -> int:
        return len(self.eligible_rows)


class _SingleValueAction(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        seen = getattr(namespace, "_seen_options", None)
        if seen is None:
            seen = set()
            namespace._seen_options = seen
        if self.dest in seen:
            parser.error("duplicate option")
        seen.add(self.dest)
        setattr(namespace, self.dest, values)


class _SafeArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _OpError("INVALID_ARGS")


def _build_parser() -> _SafeArgumentParser:
    parser = _SafeArgumentParser(
        prog="python -m pjt03.entrypoints.cleanup_materials",
        allow_abbrev=False,
        description="Count or clean up course observe materials for the approved retention period.",
    )
    parser.add_argument(
        "--account-id",
        required=True,
        action=_SingleValueAction,
        help="Expected 12-digit AWS account ID.",
    )
    parser.add_argument(
        "--reason",
        required=True,
        choices=REASONS,
        action=_SingleValueAction,
        help="Cleanup reason.",
    )
    parser.add_argument(
        "--completion-record",
        action=_SingleValueAction,
        help="Absolute path to the private comparison record. Required for completed deletion.",
    )
    parser.add_argument(
        "--confirm-delete",
        default=None,
        action=_SingleValueAction,
        help="Exact retention policy ID to enable deletion.",
    )
    parser.add_argument(
        "--collector-stopped",
        action="store_true",
        help="Confirm the collector is stopped before deleting.",
    )
    return parser


def _parse_args(argv: Sequence[str] | None) -> tuple[str, str, bool, str | None]:
    parser = _build_parser()
    ns = parser.parse_args(list(argv) if argv is not None else None)
    account_id = ns.account_id
    if not isinstance(account_id, str) or not ACCOUNT_ID_RE.fullmatch(account_id):
        raise _OpError("INVALID_ARGS")
    reason = ns.reason
    if reason not in REASONS or (ns.completion_record is not None and reason != "completed"):
        raise _OpError("INVALID_ARGS")
    confirm_delete = ns.confirm_delete
    collector_stopped = bool(ns.collector_stopped)
    if confirm_delete is not None:
        if not isinstance(confirm_delete, str) or not hmac.compare_digest(
            confirm_delete, TARGET_POLICY_ID
        ):
            raise _OpError("INVALID_ARGS")
        if not collector_stopped:
            raise _OpError("COLLECTOR_NOT_STOPPED")
    return account_id, reason, confirm_delete is not None, ns.completion_record


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError
    return record


def _completion_time(path: str, account_id: str, now: datetime) -> datetime:
    """Check the operator's reconciliation record without echoing the path or contents."""
    try:
        source = Path(path)
        repo = Path(__file__).resolve().parents[3]
        if not source.is_absolute() or source.resolve().is_relative_to(repo):
            raise ValueError
        flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
        fd = os.open(source, flags)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= RECORD_LIMIT:
                raise ValueError
            raw = os.read(fd, RECORD_LIMIT + 1)
        finally:
            os.close(fd)
        if len(raw) != info.st_size:
            raise ValueError
        record = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields)
        if (
            not isinstance(record, dict)
            or set(record) != RECORD_FIELDS
            or record["account_id"] != account_id
            or record["policy_id"] != TARGET_POLICY_ID
            or record["reconciled"] is not True
        ):
            raise ValueError
        for key in ("started_at", "completed_at"):
            if not TIMESTAMP.fullmatch(record[key]):
                raise ValueError
        start = utc(datetime.fromisoformat(record["started_at"]))
        end = utc(datetime.fromisoformat(record["completed_at"]))
        if not utc(COMPARE_START) <= start < end < utc(MATERIAL_EXPIRES_AT) or end > now:
            raise ValueError
        return end
    except OSError, ValueError, TypeError, RecursionError, OverflowError:
        raise _OpError("COMPLETION_INVALID") from None


def _aws_config() -> Config:
    return Config(
        retries={"total_max_attempts": 1},
        proxies={},
        connect_timeout=2,
        read_timeout=5,
        ignore_configured_endpoint_urls=True,
    )


def _safe_close(client: Any) -> None:
    close = getattr(client, "close", None)
    if callable(close):
        with contextlib.suppress(Exception):
            close()


def _require_profile(env: Mapping[str, str]) -> str:
    profile = env.get("AWS_PROFILE")
    if not isinstance(profile, str) or not profile.strip() or profile != profile.strip():
        raise _OpError("MISSING_PROFILE")
    return profile


def _build_session(env: Mapping[str, str]) -> Any:
    profile = _require_profile(env)
    try:
        return boto3.session.Session(profile_name=profile, region_name=COURSE_REGION)
    except Exception:
        raise _OpError("AWS_CLIENT_ERROR") from None


def _build_sts_client(session: Any) -> Any:
    try:
        client = session.client(
            "sts",
            region_name=COURSE_REGION,
            endpoint_url=STS_ENDPOINT,
            config=_aws_config(),
        )
    except Exception:
        raise _OpError("AWS_CLIENT_ERROR") from None
    if getattr(getattr(client, "meta", None), "endpoint_url", None) != STS_ENDPOINT:
        _safe_close(client)
        raise _OpError("ENDPOINT_DENIED")
    return client


def _build_ddb_client(session: Any) -> Any:
    try:
        client = session.client(
            "dynamodb",
            region_name=COURSE_REGION,
            endpoint_url=None,
            config=_aws_config(),
        )
    except Exception:
        raise _OpError("AWS_CLIENT_ERROR") from None
    if getattr(getattr(client, "meta", None), "endpoint_url", None) != DDB_ENDPOINT:
        _safe_close(client)
        raise _OpError("ENDPOINT_DENIED")
    return client


def _verify_schedule(session: Any, account_id: str, client: Any = None, *, disabled=False) -> None:
    """An operator flag alone cannot establish that the observation schedule has ended."""
    owned = client is None
    try:
        if owned:
            client = session.client(
                "scheduler",
                region_name=COURSE_REGION,
                endpoint_url=SCHEDULER_ENDPOINT,
                config=_aws_config(),
            )
            if client.meta.endpoint_url != SCHEDULER_ENDPOINT:
                raise _OpError("ENDPOINT_DENIED")
        schedule = client.get_schedule(GroupName=SCHEDULE_GROUP, Name=SCHEDULE_NAME)
        arn = f"arn:aws:scheduler:{COURSE_REGION}:{account_id}:schedule/{SCHEDULE_GROUP}/{SCHEDULE_NAME}"
        if schedule["Arn"] != arn:
            raise _OpError("COLLECTOR_UNVERIFIED")
        if schedule["State"] == "DISABLED":
            return
        if schedule["State"] != "ENABLED":
            raise _OpError("COLLECTOR_UNVERIFIED")
        if disabled:
            raise _OpError("SCHEDULE_NOT_STOPPED")
        # EndDate is not effective for one-time schedules. The observation is a fixed cron.
        if schedule["ScheduleExpression"].startswith("cron(") and utc(schedule["EndDate"]) <= utc(
            CAPTURE_END
        ):
            return
        raise _OpError("SCHEDULE_NOT_STOPPED")
    except _OpError:
        raise
    except Exception:
        raise _OpError("COLLECTOR_UNVERIFIED") from None
    finally:
        if owned:
            _safe_close(client)


def _verify_drain(session, account, now, client=None):
    """Fail closed on a live or recently changed collector. Never log its environment."""
    owned = client is None
    endpoint = f"https://lambda.{COURSE_REGION}.amazonaws.com"
    try:
        if owned:
            client = session.client(
                "lambda", region_name=COURSE_REGION, endpoint_url=endpoint, config=_aws_config()
            )
            if client.meta.endpoint_url != endpoint:
                raise _OpError("ENDPOINT_DENIED")
        cfg = client.get_function_configuration(FunctionName=SCHEDULE_NAME)
        arn = f"arn:aws:lambda:{COURSE_REGION}:{account}:function:{SCHEDULE_NAME}"
        env = cfg["Environment"]
        variables = env["Variables"]
        if (
            cfg["FunctionArn"] != arn
            or cfg["LastUpdateStatus"] != "Successful"
            or "Error" in env
            or variables.get("PJT03_PURPOSE") != "observe"
            or variables.get("PJT03_ENV") != "course"
            or (
                variables.get("PJT03_FETCH_ENABLED") != "false"
                and variables.get("PJT03_MATERIALS_POLICY")
            )
            or (now - utc(datetime.fromisoformat(cfg["LastModified"]))).total_seconds() < 780
        ):
            raise _OpError("COLLECTOR_UNVERIFIED")
    except _OpError:
        raise
    except Exception:
        raise _OpError("COLLECTOR_UNVERIFIED") from None
    finally:
        if owned:
            _safe_close(client)


def _verify_account(sts_client: Any, expected_account_id: str) -> None:
    try:
        identity = sts_client.get_caller_identity()
    except Exception:
        raise _OpError("STS_FAILED") from None
    if not isinstance(identity, dict):
        raise _OpError("STS_FAILED")
    actual = identity.get("Account")
    if not isinstance(actual, str) or not ACCOUNT_ID_RE.fullmatch(actual):
        raise _OpError("ACCOUNT_MISMATCH")
    if not hmac.compare_digest(actual, expected_account_id):
        raise _OpError("ACCOUNT_MISMATCH")


def _read_str(item: dict[str, Any], key: str) -> str | None:
    attr = item.get(key)
    if not isinstance(attr, dict) or set(attr) != {"S"}:
        return None
    val = attr["S"]
    return val if isinstance(val, str) else None


def _read_pos_int(item: dict[str, Any], key: str) -> tuple[int, str] | None:
    attr = item.get(key)
    if not isinstance(attr, dict) or set(attr) != {"N"}:
        return None
    raw = attr["N"]
    if not isinstance(raw, str) or not raw or raw != raw.strip():
        return None
    try:
        dec = Decimal(raw)
    except InvalidOperation:
        return None
    if not dec.is_finite() or dec.adjusted() > 15 or dec != dec.to_integral_value():
        return None
    value = int(dec)
    if value <= 0:
        return None
    return value, raw


def _parse_row(item: object) -> _MaterialRow | None:
    if not isinstance(item, dict):
        return None
    pk = _read_str(item, "pk")
    sk = _read_str(item, "sk")
    policy_id = _read_str(item, "policy_id")
    if (
        pk is None
        or not pk.startswith(PK_PREFIX)
        or len(pk) <= len(PK_PREFIX)
        or sk is None
        or not sk.startswith(SK_PREFIX)
        or len(sk) <= len(SK_PREFIX)
        or policy_id != TARGET_POLICY_ID
    ):
        return None
    expires = _read_pos_int(item, "expires_at")
    ttl = _read_pos_int(item, "ttl")
    if expires is None or ttl is None:
        return None
    expires_at_ms, expires_at_raw = expires
    ttl_s, ttl_raw = ttl
    return _MaterialRow(
        pk=pk,
        sk=sk,
        policy_id=policy_id,
        expires_at_ms=expires_at_ms,
        expires_at_raw=expires_at_raw,
        ttl_s=ttl_s,
        ttl_raw=ttl_raw,
    )


def _is_eligible(
    row: _MaterialRow, reason: str, completed_at: datetime | None, now_ms: int
) -> bool:
    if reason == "revoked":
        return True
    if reason == "completed":
        return completed_at is not None and millis(completed_at) <= now_ms
    if reason == "expired":
        return now_ms >= row.expires_at_ms
    raise _OpError("INVALID_ARGS")


def _scan_table(
    ddb_client: Any, reason: str, completed_at: datetime | None, now_ms: int
) -> _ScanSummary:
    params: dict[str, Any] = {
        "TableName": MATERIALS_TABLE,
        "ConsistentRead": True,
        "ProjectionExpression": PROJECTION_EXPRESSION,
        "ExpressionAttributeNames": dict(PROJECTION_NAMES),
    }
    scanned = 0
    matched = 0
    unknown = 0
    eligible_rows: list[_MaterialRow] = []
    seen_keys: set[tuple[str, str]] = set()

    while True:
        try:
            response = ddb_client.scan(**params)
        except Exception:
            raise _OpError("SCAN_FAILED") from None
        if not isinstance(response, dict):
            raise _OpError("SCAN_FAILED")
        items = response.get("Items")
        if items is None:
            items = []
        if not isinstance(items, list):
            raise _OpError("SCAN_FAILED")
        for item in items:
            scanned += 1
            row = _parse_row(item)
            if row is None:
                unknown += 1
                continue
            key = (row.pk, row.sk)
            if key in seen_keys:
                raise _OpError("SCAN_FAILED")
            seen_keys.add(key)
            matched += 1
            if _is_eligible(row, reason, completed_at, now_ms):
                eligible_rows.append(row)
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break
        if not isinstance(last_key, dict) or last_key == params.get("ExclusiveStartKey"):
            raise _OpError("SCAN_FAILED")
        params["ExclusiveStartKey"] = last_key

    return _ScanSummary(
        scanned=scanned,
        matched=matched,
        eligible_rows=tuple(eligible_rows),
        unknown=unknown,
    )


def _delete_rows(ddb_client: Any, rows: Sequence[_MaterialRow]) -> tuple[int, int, bool]:
    deleted = 0
    failed = 0
    aborted = False
    for row in rows:
        try:
            ddb_client.delete_item(
                TableName=MATERIALS_TABLE,
                Key={"pk": {"S": row.pk}, "sk": {"S": row.sk}},
                ConditionExpression=DELETE_CONDITION,
                ExpressionAttributeNames=dict(DELETE_NAMES),
                ExpressionAttributeValues={
                    ":policy_id": {"S": row.policy_id},
                    ":expires_at": {"N": row.expires_at_raw},
                    ":ttl": {"N": row.ttl_raw},
                },
            )
            deleted += 1
        except ClientError as exc:
            failed += 1
            err = exc.response.get("Error", {}) if isinstance(exc.response, dict) else {}
            code = err.get("Code") if isinstance(err, dict) else None
            if code != "ConditionalCheckFailedException":
                aborted = True
                break
        except Exception:
            failed += 1
            aborted = True
            break
    return deleted, failed, aborted


def _emit(out: TextIO, payload: dict[str, Any]) -> None:
    out.write(json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n")


def _safe_now_iso(clock: Clock | None) -> str:
    try:
        active = Clock() if clock is None else clock
        return utc(active.now()).astimezone(JST).isoformat()
    except Exception:
        return utc(Clock().now()).astimezone(JST).isoformat()


def _extract_valid_reason(argv: Sequence[str] | None) -> str | None:
    if argv is None:
        return None
    items = list(argv)
    for idx, token in enumerate(items):
        if token == "--reason" and idx + 1 < len(items) and items[idx + 1] in REASONS:
            return items[idx + 1]
        if token.startswith("--reason="):
            candidate = token.split("=", 1)[1]
            if candidate in REASONS:
                return candidate
    return None


def _counts_dict(
    initial: _ScanSummary,
    recount: _ScanSummary,
    *,
    deleted: int,
    failed: int,
) -> dict[str, int]:
    return {
        "scanned": initial.scanned,
        "matched": initial.matched,
        "eligible": initial.eligible,
        "unknown": initial.unknown,
        "deleted": deleted,
        "failed": failed,
        "remaining": recount.matched + recount.unknown,
        "remaining_matched": recount.matched,
        "remaining_eligible": recount.eligible,
        "remaining_unknown": recount.unknown,
    }


def _emit_failure(
    out: TextIO,
    *,
    outcome: str,
    now_iso: str,
    reason: str | None = None,
    delete_mode: bool | None = None,
    extra: Mapping[str, Any] | None = None,
) -> None:
    payload: dict[str, Any] = {
        "status": "FAILED",
        "outcome": outcome,
        "checked_at": now_iso,
    }
    if reason is not None:
        payload["reason"] = reason
    if delete_mode is not None:
        payload["mode"] = "delete" if delete_mode else "count"
    if extra is not None:
        payload.update(extra)
    _emit(out, payload)


def _resolve_clients(
    env_map: Mapping[str, str],
    account_id: str,
    sts_client: Any,
    ddb_client: Any,
    owned_clients: list[Any],
) -> tuple[Any, Any]:
    if (sts_client is None) != (ddb_client is None):
        raise _OpError("CONFIG_INVALID")

    if sts_client is None:
        session = _build_session(env_map)
        active_sts = _build_sts_client(session)
        owned_clients.append(active_sts)
    else:
        session = None
        active_sts = sts_client

    _verify_account(active_sts, account_id)

    if ddb_client is None:
        active_ddb = _build_ddb_client(session)
        owned_clients.append(active_ddb)
    else:
        active_ddb = ddb_client

    return session, active_ddb


def _run_delete(
    active_ddb: Any,
    initial: _ScanSummary,
    reason: str,
    completed_at: datetime | None,
    now_ms: int,
    now_iso: str,
    out: TextIO,
) -> int:
    deleted, failed, aborted = _delete_rows(active_ddb, initial.eligible_rows)
    try:
        recount = _scan_table(active_ddb, reason, completed_at, now_ms)
    except _OpError:
        _emit_failure(
            out,
            outcome="RECOUNT_FAILED",
            now_iso=now_iso,
            reason=reason,
            delete_mode=True,
            extra={
                "counts": {
                    "scanned": initial.scanned,
                    "matched": initial.matched,
                    "eligible": initial.eligible,
                    "unknown": initial.unknown,
                    "deleted": deleted,
                    "failed": failed,
                }
            },
        )
        return 1

    counts = _counts_dict(initial, recount, deleted=deleted, failed=failed)
    if failed > 0 or aborted:
        status = "FAILED" if deleted == 0 else "INCOMPLETE"
        outcome = "DELETE_FAILED"
        exit_code = 1
    elif recount.eligible > 0 or recount.matched > 0:
        status = "INCOMPLETE"
        outcome = "UNPROCESSED_ROWS"
        exit_code = 1
    elif recount.unknown > 0:
        status = "INCOMPLETE"
        outcome = "FOLLOW_UP_UNKNOWN_ROWS"
        exit_code = 1
    else:
        status = "DONE"
        outcome = "OK"
        exit_code = 0

    _emit(
        out,
        {
            "status": status,
            "outcome": outcome,
            "reason": reason,
            "mode": "delete",
            "checked_at": now_iso,
            **({"completed_at": completed_at.astimezone(JST).isoformat()} if completed_at else {}),
            "counts": counts,
        },
    )
    return exit_code


def run(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    clock: Clock | None = None,
    sts_client: Any = None,
    ddb_client: Any = None,
    scheduler_client: Any = None,
    lambda_client: Any = None,
    stdout: TextIO | None = None,
) -> int:
    """Execute the operator cleanup/count workflow and return an exit status code."""
    out = sys.stdout if stdout is None else stdout
    env_map = os.environ if env is None else env
    owned_clients: list[Any] = []
    reason: str | None = None
    delete_mode: bool | None = None
    now_iso = _safe_now_iso(clock)

    try:
        try:
            account_id, reason, delete_mode, record_path = _parse_args(argv)
        except SystemExit as exc:
            if exc.code == 0:
                return 0
            raise _OpError("INVALID_ARGS") from None

        active_clock = Clock() if clock is None else clock
        try:
            now = utc(active_clock.now())
            now_ms = millis(now)
            now_iso = now.astimezone(JST).isoformat()
        except Exception:
            raise _OpError("INVALID_CLOCK") from None

        completed_at = None
        if reason == "completed":
            if delete_mode and now <= utc(COMPARE_START):
                raise _OpError("NOT_DUE")
            if record_path is not None:
                completed_at = _completion_time(record_path, account_id, now)
            elif delete_mode:
                raise _OpError("COMPLETION_REQUIRED")

        session, active_ddb = _resolve_clients(
            env_map, account_id, sts_client, ddb_client, owned_clients
        )
        if delete_mode and reason == "revoked":
            _verify_schedule(session, account_id, scheduler_client, disabled=True)
            _verify_drain(session, account_id, now, lambda_client)
        initial = _scan_table(active_ddb, reason, completed_at, now_ms)

        if not delete_mode:
            outcome = "FOLLOW_UP_UNKNOWN_ROWS" if initial.unknown > 0 else "OK"
            if outcome == "OK" and reason == "completed" and completed_at is None:
                outcome = "COMPLETION_REQUIRED"
            _emit(
                out,
                {
                    "status": "DONE",
                    "outcome": outcome,
                    "reason": reason,
                    "mode": "count",
                    "checked_at": now_iso,
                    "counts": _counts_dict(initial, initial, deleted=0, failed=0),
                },
            )
            return 0

        if reason == "completed" and initial.eligible:
            _verify_schedule(session, account_id, scheduler_client)
        return _run_delete(active_ddb, initial, reason, completed_at, now_ms, now_iso, out)
    except _OpError as exc:
        raw_argv = sys.argv[1:] if argv is None else argv
        valid_reason = reason if reason in REASONS else _extract_valid_reason(raw_argv)
        _emit_failure(
            out,
            outcome=exc.reason,
            now_iso=now_iso,
            reason=valid_reason,
            delete_mode=delete_mode,
        )
        return 2 if exc.reason in ("INVALID_ARGS", "COLLECTOR_NOT_STOPPED") else 1
    except Exception:
        raw_argv = sys.argv[1:] if argv is None else argv
        valid_reason = reason if reason in REASONS else _extract_valid_reason(raw_argv)
        _emit_failure(out, outcome="UNEXPECTED", now_iso=now_iso, reason=valid_reason)
        return 1
    finally:
        for client in owned_clients:
            _safe_close(client)


def main(argv: Sequence[str] | None = None) -> int:
    return run(argv)


if __name__ == "__main__":
    raise SystemExit(main())
