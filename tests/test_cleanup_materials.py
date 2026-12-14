"""Synthetic offline tests for the course observe materials cleanup CLI."""

import io
import json
import logging
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import Mock

import boto3
import pytest
from botocore.config import Config
from botocore.exceptions import ClientError

from pjt03.collection.materials import MATERIAL_EXPIRES_AT
from pjt03.common.clock import JST, FixtureClock, millis
from pjt03.entrypoints import cleanup_materials

ACCOUNT_ID = "123456789012"
OTHER_ACCOUNT_ID = "999988887777"
POLICY_ID = "arxiv-cs-cl-abstract-20261214"
TABLE_NAME = "pjt03-course-observe-materials"
EXPECTED_PROJECTION = {"pk", "sk", "policy_id", "ttl", "expires_at"}


def _item(
    pk: str,
    sk: str,
    *,
    policy_id: str | None = POLICY_ID,
    expires_at: int | None = 1_798_383_600_000,
    ttl: int | None = 1_798_383_600,
    text: str = "SENSITIVE_ABSTRACT_TEXT",
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "pk": {"S": pk},
        "sk": {"S": sk},
        "text": {"S": text},
    }
    if policy_id is not None:
        row["policy_id"] = {"S": policy_id}
    if expires_at is not None:
        row["expires_at"] = {"N": str(expires_at)}
    if ttl is not None:
        row["ttl"] = {"N": str(ttl)}
    return row


class FakeSTSClient:
    def __init__(
        self,
        *,
        account: str = ACCOUNT_ID,
        error: Exception | None = None,
        call_log: list[str] | None = None,
    ):
        self.account = account
        self.error = error
        self.calls = 0
        self.call_log = call_log if call_log is not None else []

    def get_caller_identity(self) -> dict[str, str]:
        self.calls += 1
        self.call_log.append("sts:get_caller_identity")
        if self.error is not None:
            raise self.error
        return {
            "Account": self.account,
            "Arn": f"arn:aws:sts::{self.account}:assumed-role/secret-op-role/session",
            "UserId": "AROASECRETUSERID:session",
        }


class FakeDDBClient:
    def __init__(
        self,
        items: list[dict[str, Any]],
        *,
        page_size: int = 2,
        call_log: list[str] | None = None,
        scan_error: Exception | None = None,
        scan_error_on_call: int | None = None,
        delete_error_for_keys: dict[tuple[str, str], Exception] | None = None,
        keep_keys_on_delete: set[tuple[str, str]] | None = None,
    ):
        self.items = [dict(row) for row in items]
        self.page_size = page_size
        self.call_log = call_log if call_log is not None else []
        self.scan_error = scan_error
        self.scan_error_on_call = scan_error_on_call
        self.delete_error_for_keys = delete_error_for_keys or {}
        self.keep_keys_on_delete = keep_keys_on_delete or set()
        self.scan_calls: list[dict[str, Any]] = []
        self.delete_calls: list[dict[str, Any]] = []

    def scan(self, **kwargs: Any) -> dict[str, Any]:
        self.scan_calls.append(kwargs)
        self.call_log.append("ddb:scan")
        if self.scan_error is not None and (
            self.scan_error_on_call is None or len(self.scan_calls) == self.scan_error_on_call
        ):
            raise self.scan_error

        assert kwargs["TableName"] == TABLE_NAME
        assert kwargs["ConsistentRead"] is True
        assert "FilterExpression" not in kwargs

        names = kwargs["ExpressionAttributeNames"]
        proj_tokens = [tok.strip() for tok in kwargs["ProjectionExpression"].split(",")]
        projected = {names[tok] for tok in proj_tokens}
        assert projected == EXPECTED_PROJECTION
        assert "text" not in projected

        start_idx = 0
        if "ExclusiveStartKey" in kwargs:
            start_idx = int(kwargs["ExclusiveStartKey"]["idx"]["N"])

        page_raw = self.items[start_idx : start_idx + self.page_size]
        page_out = [{k: v for k, v in row.items() if k in EXPECTED_PROJECTION} for row in page_raw]
        next_idx = start_idx + len(page_raw)
        response: dict[str, Any] = {"Items": page_out}
        if next_idx < len(self.items):
            response["LastEvaluatedKey"] = {"idx": {"N": str(next_idx)}}
        return response

    def delete_item(self, **kwargs: Any) -> dict[str, Any]:
        self.delete_calls.append(kwargs)
        self.call_log.append("ddb:delete_item")

        assert kwargs["TableName"] == TABLE_NAME
        assert "ReturnValues" not in kwargs

        key = (kwargs["Key"]["pk"]["S"], kwargs["Key"]["sk"]["S"])
        if key in self.delete_error_for_keys:
            raise self.delete_error_for_keys[key]

        names = kwargs["ExpressionAttributeNames"]
        values = kwargs["ExpressionAttributeValues"]
        cond = kwargs["ConditionExpression"]
        for placeholder, attr in (
            ("#policy_id", "policy_id"),
            ("#expires_at", "expires_at"),
            ("#ttl", "ttl"),
        ):
            assert names[placeholder] == attr
            assert placeholder in cond

        target_idx = next(
            (
                idx
                for idx, row in enumerate(self.items)
                if row.get("pk", {}).get("S") == key[0] and row.get("sk", {}).get("S") == key[1]
            ),
            None,
        )
        if target_idx is None:
            raise ClientError(
                {"Error": {"Code": "ConditionalCheckFailedException", "Message": "missing"}},
                "DeleteItem",
            )
        row = self.items[target_idx]
        if (
            row.get("policy_id") != values[":policy_id"]
            or row.get("expires_at") != values[":expires_at"]
            or row.get("ttl") != values[":ttl"]
        ):
            raise ClientError(
                {"Error": {"Code": "ConditionalCheckFailedException", "Message": "mismatch"}},
                "DeleteItem",
            )
        if key not in self.keep_keys_on_delete:
            del self.items[target_idx]
        return {}


def _run_cli(
    args: list[str],
    *,
    at: datetime,
    sts: FakeSTSClient | None = None,
    ddb: FakeDDBClient | None = None,
    scheduler: Any = None,
    function: Any = None,
    env: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any], str]:
    buf = io.StringIO()
    if "revoked" in args:
        if scheduler is None:
            scheduler = Mock()
            scheduler.get_schedule.return_value = SCHEDULE | {"State": "DISABLED"}
        if function is None:
            function = Mock()
            function.get_function_configuration.return_value = stopped_function()
    code = cleanup_materials.run(
        args,
        env={} if env is None else env,
        clock=FixtureClock(at),
        sts_client=sts,
        ddb_client=ddb,
        scheduler_client=scheduler,
        lambda_client=function,
        stdout=buf,
    )
    raw = buf.getvalue()
    return code, json.loads(raw), raw


def test_count_only_default_paginated_and_no_sensitive_output():
    at = datetime(2026, 12, 20, 18, 0, 0, tzinfo=JST)
    call_log: list[str] = []
    items = [
        _item("ITEM#s#a1", "INPUT#v1#m1", text="SECRET_BODY_1"),
        _item("ITEM#s#a2", "INPUT#v1#m2", text="SECRET_BODY_2"),
        _item("ITEM#s#a3", "INPUT#v1#m3", text="SECRET_BODY_3"),
        _item("ITEM#s#a4", "INPUT#v1#m4", text="SECRET_BODY_4"),
        _item("ITEM#s#a5", "INPUT#v1#m5", text="SECRET_BODY_5"),
        _item("ITEM#s#u1", "INPUT#v1#u1", policy_id="other-policy", text="SECRET_OTHER"),
    ]
    sts = FakeSTSClient(call_log=call_log)
    ddb = FakeDDBClient(items, page_size=2, call_log=call_log)

    code, data, raw = _run_cli(
        ["--account-id", ACCOUNT_ID, "--reason", "revoked"],
        at=at,
        sts=sts,
        ddb=ddb,
    )

    assert code == 0
    assert data["status"] == "DONE"
    assert data["outcome"] == "FOLLOW_UP_UNKNOWN_ROWS"
    assert data["reason"] == "revoked"
    assert data["mode"] == "count"
    assert data["counts"] == {
        "scanned": 6,
        "matched": 5,
        "eligible": 5,
        "unknown": 1,
        "deleted": 0,
        "failed": 0,
        "remaining": 6,
        "remaining_matched": 5,
        "remaining_eligible": 5,
        "remaining_unknown": 1,
    }
    assert call_log == ["sts:get_caller_identity", "ddb:scan", "ddb:scan", "ddb:scan"]
    assert ddb.delete_calls == []
    assert len(ddb.items) == 6
    for secret in (
        "SECRET_BODY",
        "SECRET_OTHER",
        "other-policy",
        "ITEM#s#",
        ACCOUNT_ID,
        "AROASECRET",
    ):
        assert secret not in raw


def test_deletion_requires_confirm_delete_constant_and_collector_stopped():
    at = datetime(2026, 12, 20, 18, 0, 0, tzinfo=JST)
    sts = FakeSTSClient()
    ddb = FakeDDBClient([_item("ITEM#s#a1", "INPUT#v1#m1")])

    code_bad, data_bad, _ = _run_cli(
        [
            "--account-id",
            ACCOUNT_ID,
            "--reason",
            "revoked",
            "--confirm-delete",
            "wrong-policy",
            "--collector-stopped",
        ],
        at=at,
        sts=sts,
        ddb=ddb,
    )
    assert code_bad != 0
    assert data_bad["status"] == "FAILED"
    assert sts.calls == 0
    assert ddb.scan_calls == []
    assert ddb.delete_calls == []

    code_missing_stop, data_missing_stop, _ = _run_cli(
        [
            "--account-id",
            ACCOUNT_ID,
            "--reason",
            "revoked",
            "--confirm-delete",
            POLICY_ID,
        ],
        at=at,
        sts=sts,
        ddb=ddb,
    )
    assert code_missing_stop != 0
    assert data_missing_stop["outcome"] == "COLLECTOR_NOT_STOPPED"
    assert sts.calls == 0
    assert ddb.scan_calls == []
    assert ddb.delete_calls == []

    code_stop_only, data_stop_only, _ = _run_cli(
        [
            "--account-id",
            ACCOUNT_ID,
            "--reason",
            "revoked",
            "--collector-stopped",
        ],
        at=at,
        sts=sts,
        ddb=ddb,
    )
    assert code_stop_only == 0
    assert data_stop_only["mode"] == "count"
    assert ddb.delete_calls == []
    assert len(ddb.items) == 1


def test_rejects_table_arg_and_bad_account_id_without_aws_calls():
    at = datetime(2026, 12, 20, 18, 0, 0, tzinfo=JST)
    sts = FakeSTSClient()
    ddb = FakeDDBClient([_item("ITEM#s#a1", "INPUT#v1#m1")])

    for bad_args in (
        ["--account-id", ACCOUNT_ID, "--reason", "revoked", "--table", "secret-table"],
        ["--account-id", "12345", "--reason", "revoked"],
        ["--account-id", "12345678901a", "--reason", "revoked"],
        ["--account-id", "\u0661" * 12, "--reason", "revoked"],
    ):
        code, data, raw = _run_cli(bad_args, at=at, sts=sts, ddb=ddb)
        assert code != 0
        assert data["status"] == "FAILED"
        assert data["outcome"] == "INVALID_ARGS"
        assert "secret-table" not in raw
        assert sts.calls == 0
        assert ddb.scan_calls == []
        assert ddb.delete_calls == []


def test_operator_requires_explicit_aws_profile_and_pins_clients(monkeypatch):
    at = datetime(2026, 12, 20, 18, 0, 0, tzinfo=JST)
    session_calls: list[dict[str, Any]] = []

    def fail_if_called(*args: Any, **kwargs: Any) -> Any:
        session_calls.append({"args": args, "kwargs": kwargs})
        raise AssertionError("Session must not be constructed without AWS_PROFILE")

    monkeypatch.setattr(boto3.session, "Session", fail_if_called)

    for bad_env in (
        {},
        {"AWS_PROFILE": ""},
        {"AWS_PROFILE": "   "},
        {"AWS_ACCESS_KEY_ID": "fake", "AWS_SECRET_ACCESS_KEY": "fake"},
    ):
        buf = io.StringIO()
        code = cleanup_materials.run(
            ["--account-id", ACCOUNT_ID, "--reason", "revoked"],
            env=bad_env,
            clock=FixtureClock(at),
            stdout=buf,
        )
        assert code != 0
        assert json.loads(buf.getvalue())["outcome"] == "MISSING_PROFILE"
        assert session_calls == []

    created_clients: list[dict[str, Any]] = []
    closed: list[str] = []

    class FakeMeta:
        def __init__(self, endpoint_url: str):
            self.endpoint_url = endpoint_url

    class WiredSTS(FakeSTSClient):
        def __init__(self):
            super().__init__()
            self.meta = FakeMeta("https://sts.us-east-1.amazonaws.com")

        def close(self) -> None:
            closed.append("sts")

    class WiredDDB(FakeDDBClient):
        def __init__(self):
            super().__init__([])
            self.meta = FakeMeta("https://dynamodb.us-east-1.amazonaws.com")

        def close(self) -> None:
            closed.append("ddb")

    class FakeSession:
        def __init__(self, *, profile_name: str, region_name: str):
            session_calls.append({"profile_name": profile_name, "region_name": region_name})

        def client(self, service: str, **kwargs: Any) -> Any:
            created_clients.append({"service": service, **kwargs})
            if service == "sts":
                return WiredSTS()
            if service == "dynamodb":
                return WiredDDB()
            raise AssertionError(f"unexpected service {service}")

    monkeypatch.setattr(boto3.session, "Session", FakeSession)

    buf = io.StringIO()
    code = cleanup_materials.run(
        ["--account-id", ACCOUNT_ID, "--reason", "revoked"],
        env={
            "AWS_PROFILE": "course-operator",
            "AWS_ENDPOINT_URL": "https://evil.invalid",
            "HTTP_PROXY": "http://proxy.invalid:8080",
        },
        clock=FixtureClock(at),
        stdout=buf,
    )
    assert code == 0
    assert session_calls == [{"profile_name": "course-operator", "region_name": "us-east-1"}]
    assert [c["service"] for c in created_clients] == ["sts", "dynamodb"]
    assert created_clients[0]["endpoint_url"] == "https://sts.us-east-1.amazonaws.com"
    assert created_clients[1]["endpoint_url"] is None
    for call in created_clients:
        assert call["region_name"] == "us-east-1"
        cfg = call["config"]
        assert isinstance(cfg, Config)
        assert cfg.retries == {"total_max_attempts": 1}
        assert cfg.proxies == {}
        assert cfg.ignore_configured_endpoint_urls is True
    assert closed == ["sts", "ddb"]
    assert "course-operator" not in buf.getvalue()

    class BadEndpointSession:
        def __init__(self, *, profile_name: str, region_name: str):
            pass

        def client(self, service: str, **kwargs: Any) -> Any:
            bad = WiredSTS()
            bad.meta = FakeMeta("http://127.0.0.1:8000")
            return bad

    closed.clear()
    monkeypatch.setattr(boto3.session, "Session", BadEndpointSession)
    buf_bad = io.StringIO()
    code_bad = cleanup_materials.run(
        ["--account-id", ACCOUNT_ID, "--reason", "revoked"],
        env={"AWS_PROFILE": "course-operator"},
        clock=FixtureClock(at),
        stdout=buf_bad,
    )
    assert code_bad != 0
    assert json.loads(buf_bad.getvalue())["outcome"] == "ENDPOINT_DENIED"
    assert closed == ["sts"]


def test_sts_mismatch_and_sts_error_abort_before_ddb():
    at = datetime(2026, 12, 20, 18, 0, 0, tzinfo=JST)
    ddb = FakeDDBClient([_item("ITEM#s#a1", "INPUT#v1#m1")])

    sts_wrong = FakeSTSClient(account=OTHER_ACCOUNT_ID)
    code_mismatch, data_mismatch, raw_mismatch = _run_cli(
        [
            "--account-id",
            ACCOUNT_ID,
            "--reason",
            "revoked",
            "--confirm-delete",
            POLICY_ID,
            "--collector-stopped",
        ],
        at=at,
        sts=sts_wrong,
        ddb=ddb,
    )
    assert code_mismatch != 0
    assert data_mismatch["outcome"] == "ACCOUNT_MISMATCH"
    assert ddb.scan_calls == []
    assert ddb.delete_calls == []
    assert ACCOUNT_ID not in raw_mismatch
    assert OTHER_ACCOUNT_ID not in raw_mismatch

    sts_err = FakeSTSClient(
        error=ClientError(
            {"Error": {"Code": "ExpiredToken", "Message": "SECRET_TOKEN_MATERIAL"}},
            "GetCallerIdentity",
        )
    )
    code_err, data_err, raw_err = _run_cli(
        ["--account-id", ACCOUNT_ID, "--reason", "revoked"],
        at=at,
        sts=sts_err,
        ddb=ddb,
    )
    assert code_err != 0
    assert data_err["outcome"] == "STS_FAILED"
    assert ddb.scan_calls == []
    assert "SECRET_TOKEN_MATERIAL" not in raw_err
    assert "ExpiredToken" not in raw_err
    assert "ClientError" not in raw_err


def test_reason_revoked_deletes_early_across_pages_and_recounts():
    at = datetime(2026, 12, 20, 18, 0, 0, tzinfo=JST)
    call_log: list[str] = []
    items = [
        _item("ITEM#s#a1", "INPUT#v1#m1"),
        _item("ITEM#s#a2", "INPUT#v1#m2"),
        _item("ITEM#s#a3", "INPUT#v1#m3"),
    ]
    sts = FakeSTSClient(call_log=call_log)
    ddb = FakeDDBClient(items, page_size=2, call_log=call_log)

    code, data, _ = _run_cli(
        [
            "--account-id",
            ACCOUNT_ID,
            "--reason",
            "revoked",
            "--confirm-delete",
            POLICY_ID,
            "--collector-stopped",
        ],
        at=at,
        sts=sts,
        ddb=ddb,
    )

    assert code == 0
    assert data["status"] == "DONE"
    assert data["outcome"] == "OK"
    assert data["counts"] == {
        "scanned": 3,
        "matched": 3,
        "eligible": 3,
        "unknown": 0,
        "deleted": 3,
        "failed": 0,
        "remaining": 0,
        "remaining_matched": 0,
        "remaining_eligible": 0,
        "remaining_unknown": 0,
    }
    assert ddb.items == []
    assert len(ddb.delete_calls) == 3
    assert call_log == [
        "sts:get_caller_identity",
        "ddb:scan",
        "ddb:scan",
        "ddb:delete_item",
        "ddb:delete_item",
        "ddb:delete_item",
        "ddb:scan",
    ]


def test_reason_expired_checks_ms_expiry_and_leaves_unexpired_unprocessed():
    expiry = datetime(2026, 12, 28, 0, 0, 0, tzinfo=JST)
    expiry_ms = millis(expiry)
    ttl_s = expiry_ms // 1000

    # 1 ms before expiry: must not delete and must not signal success.
    before = expiry - timedelta(milliseconds=1)
    sts = FakeSTSClient()
    ddb = FakeDDBClient([_item("ITEM#s#a1", "INPUT#v1#m1", expires_at=expiry_ms, ttl=ttl_s)])
    code_before, data_before, _ = _run_cli(
        [
            "--account-id",
            ACCOUNT_ID,
            "--reason",
            "expired",
            "--confirm-delete",
            POLICY_ID,
            "--collector-stopped",
        ],
        at=before,
        sts=sts,
        ddb=ddb,
    )
    assert code_before != 0
    assert data_before["status"] == "INCOMPLETE"
    assert data_before["counts"]["deleted"] == 0
    assert data_before["counts"]["remaining"] == 1
    assert ddb.delete_calls == []
    assert len(ddb.items) == 1

    # Mixed rows at exact expiry of row 1: row 1 deleted, row 2 preserved, still incomplete.
    ddb_mixed = FakeDDBClient(
        [
            _item("ITEM#s#a1", "INPUT#v1#m1", expires_at=expiry_ms, ttl=ttl_s),
            _item("ITEM#s#a2", "INPUT#v1#m2", expires_at=expiry_ms + 1, ttl=ttl_s + 1),
        ]
    )
    code_mixed, data_mixed, _ = _run_cli(
        [
            "--account-id",
            ACCOUNT_ID,
            "--reason",
            "expired",
            "--confirm-delete",
            POLICY_ID,
            "--collector-stopped",
        ],
        at=expiry,
        sts=sts,
        ddb=ddb_mixed,
    )
    assert code_mixed != 0
    assert data_mixed["status"] == "INCOMPLETE"
    assert data_mixed["counts"]["deleted"] == 1
    assert data_mixed["counts"]["remaining"] == 1
    assert [row["pk"]["S"] for row in ddb_mixed.items] == ["ITEM#s#a2"]

    # When only expired rows exist, deletion completes cleanly.
    ddb_exact = FakeDDBClient([_item("ITEM#s#a1", "INPUT#v1#m1", expires_at=expiry_ms, ttl=ttl_s)])
    code_ok, data_ok, _ = _run_cli(
        [
            "--account-id",
            ACCOUNT_ID,
            "--reason",
            "expired",
            "--confirm-delete",
            POLICY_ID,
            "--collector-stopped",
        ],
        at=expiry,
        sts=sts,
        ddb=ddb_exact,
    )
    assert code_ok == 0
    assert data_ok["status"] == "DONE"
    assert data_ok["counts"]["deleted"] == 1
    assert data_ok["counts"]["remaining"] == 0


COMPLETED_COUNT = ["--account-id", ACCOUNT_ID, "--reason", "completed"]
COMPLETED_DELETE = COMPLETED_COUNT + ["--confirm-delete", POLICY_ID, "--collector-stopped"]
COMPARISON_START = datetime(2027, 2, 9, tzinfo=JST)
COMPARISON_END = COMPARISON_START + timedelta(hours=10)
RECEIPT = {
    "account_id": ACCOUNT_ID,
    "policy_id": POLICY_ID,
    "started_at": COMPARISON_START.isoformat(),
    "completed_at": "2027-02-09T01:00:00Z",
    "reconciled": True,
}
SCHEDULE = {
    "Arn": f"arn:aws:scheduler:us-east-1:{ACCOUNT_ID}:schedule/pjt03-course-observe/pjt03-course-observe-collect",
    "State": "ENABLED",
    "ScheduleExpression": "cron(0,15,30,45 * 14-27 12 ? 2026)",
    "EndDate": datetime(2026, 12, 27, 23, 59, 59, tzinfo=JST),
}


@pytest.fixture
def receipt(tmp_path):
    path = tmp_path / "private-comparison.json"
    path.write_text(json.dumps(RECEIPT))
    return path


@pytest.mark.parametrize(
    ("at", "outcome"),
    [
        (COMPARISON_START - timedelta(seconds=1), "NOT_DUE"),
        (COMPARISON_START, "NOT_DUE"),
        (COMPARISON_END, "COMPLETION_REQUIRED"),
    ],
)
def test_calendar_alone_never_allows_completed_deletion(at, outcome):
    sts = FakeSTSClient()
    ddb = FakeDDBClient([_item("ITEM#s#a1", "INPUT#v1#m1")])
    code, data, _ = _run_cli(COMPLETED_DELETE, at=at, sts=sts, ddb=ddb)
    assert code != 0 and data["outcome"] == outcome
    assert sts.calls == 0 and not ddb.scan_calls and not ddb.delete_calls

    code, data, _ = _run_cli(COMPLETED_COUNT, at=at, sts=sts, ddb=ddb)
    assert code == 0 and data["outcome"] == "COMPLETION_REQUIRED"
    assert data["counts"]["matched"] == 1 and data["counts"]["eligible"] == 0
    assert not ddb.delete_calls


@pytest.mark.parametrize(
    "change",
    [
        {"account_id": OTHER_ACCOUNT_ID},
        {"policy_id": "another-policy"},
        {"reconciled": False},
        {"reconciled": 1},
        {"started_at": "2027-02-08T14:59:59Z"},
        {"started_at": "2027-02-09T01:00:00Z"},
        {"completed_at": "2027-02-09T01:00:01Z"},
        {"completed_at": "2027-02-09T01:00:00"},
        {"completed_at": None},
        {"private": "SECRET"},
        '{"account_id":',
        json.dumps(RECEIPT).replace('{"account_id"', '{"reconciled":false,"account_id"'),
        "x" * 4097,
    ],
)
def test_invalid_completion_fails_before_aws(receipt, change):
    receipt.write_text(change if isinstance(change, str) else json.dumps(RECEIPT | change))
    sts = FakeSTSClient()
    ddb = FakeDDBClient([])
    code, data, raw = _run_cli(
        COMPLETED_DELETE + ["--completion-record", str(receipt)],
        at=COMPARISON_END,
        sts=sts,
        ddb=ddb,
    )
    assert code == 1 and data["outcome"] == "COMPLETION_INVALID"
    assert sts.calls == 0 and not ddb.scan_calls and not ddb.delete_calls
    for secret in (str(receipt), ACCOUNT_ID, OTHER_ACCOUNT_ID, "SECRET"):
        assert secret not in raw


def test_receipt_path_and_reason_are_restricted(receipt, tmp_path):
    link = tmp_path / "link"
    link.symlink_to(receipt)
    sts = FakeSTSClient()
    ddb = FakeDDBClient([])
    for path in (link, tmp_path, tmp_path / "missing", "relative.json"):
        code, data, _ = _run_cli(
            COMPLETED_DELETE + ["--completion-record", str(path)],
            at=COMPARISON_END,
            sts=sts,
            ddb=ddb,
        )
        assert code == 1 and data["outcome"] == "COMPLETION_INVALID"
    for reason in ("expired", "revoked"):
        code, data, _ = _run_cli(
            ["--account-id", ACCOUNT_ID, "--reason", reason, "--completion-record", str(receipt)],
            at=COMPARISON_END,
            sts=sts,
            ddb=ddb,
        )
        assert code == 2 and data["outcome"] == "INVALID_ARGS"
    assert sts.calls == 0 and not ddb.scan_calls and not ddb.delete_calls


def test_completed_receipt_rechecked_after_count_and_at_retention_boundary(receipt):
    ddb = FakeDDBClient([_item("ITEM#s#a1", "INPUT#v1#m1")])
    args = ["--completion-record", str(receipt)]
    sts = FakeSTSClient()
    code, data, _ = _run_cli(COMPLETED_COUNT + args, at=COMPARISON_END, sts=sts, ddb=ddb)
    assert code == 0 and data["counts"]["eligible"] == 1
    receipt.write_text(json.dumps(RECEIPT | {"completed_at": MATERIAL_EXPIRES_AT.isoformat()}))
    code, data, _ = _run_cli(COMPLETED_DELETE + args, at=MATERIAL_EXPIRES_AT, sts=sts, ddb=ddb)
    assert code == 1 and data["outcome"] == "COMPLETION_INVALID"
    assert sts.calls == 1 and not ddb.delete_calls


@pytest.mark.parametrize(
    "schedule",
    [
        SCHEDULE | {"EndDate": COMPARISON_END + timedelta(days=1)},
        SCHEDULE | {"ScheduleExpression": "at(2027-02-10T09:00:00)"},
        SCHEDULE | {"Arn": "other"},
        SCHEDULE | {"State": "UNKNOWN"},
        {},
        RuntimeError("PRIVATE"),
    ],
)
def test_unverified_scheduler_blocks_delete(receipt, schedule):
    scheduler = Mock()
    if isinstance(schedule, Exception):
        scheduler.get_schedule.side_effect = schedule
    else:
        scheduler.get_schedule.return_value = schedule
    ddb = FakeDDBClient([_item("ITEM#s#a1", "INPUT#v1#m1")])
    code, data, raw = _run_cli(
        COMPLETED_DELETE + ["--completion-record", str(receipt)],
        at=COMPARISON_END,
        sts=FakeSTSClient(),
        ddb=ddb,
        scheduler=scheduler,
    )
    assert code == 1 and data["outcome"] in ("SCHEDULE_NOT_STOPPED", "COLLECTOR_UNVERIFIED")
    assert not ddb.delete_calls and "PRIVATE" not in raw


@pytest.mark.parametrize("state", ["DISABLED", "ENABLED"])
def test_completed_count_and_delete_at_exact_reconciled_time(receipt, state):
    args = ["--completion-record", str(receipt)]
    expiry = millis(MATERIAL_EXPIRES_AT)
    ddb = FakeDDBClient([_item("ITEM#s#a1", "INPUT#v1#m1", expires_at=expiry, ttl=expiry // 1000)])
    scheduler = Mock()
    scheduler.get_schedule.return_value = SCHEDULE | {"State": state}
    clients = dict(sts=FakeSTSClient(), ddb=ddb, scheduler=scheduler)
    code, data, _ = _run_cli(COMPLETED_COUNT + args, at=COMPARISON_END, **clients)
    assert code == 0 and data["counts"]["eligible"] == 1
    assert not ddb.delete_calls
    scheduler.get_schedule.assert_not_called()

    code, data, raw = _run_cli(COMPLETED_DELETE + args, at=COMPARISON_END, **clients)
    scheduler.get_schedule.assert_called_once_with(
        GroupName="pjt03-course-observe", Name="pjt03-course-observe-collect"
    )
    assert code == 0 and data["status"] == "DONE"
    assert data["completed_at"] == COMPARISON_END.isoformat()
    assert data["counts"]["deleted"] == 1 and data["counts"]["remaining"] == 0
    assert len(ddb.delete_calls) == 1
    assert ACCOUNT_ID not in raw and str(receipt) not in raw and "SENSITIVE" not in raw


def test_operator_checks_schedule_with_verified_session(monkeypatch, receipt):
    sts = FakeSTSClient()
    sts.meta = Mock(endpoint_url=cleanup_materials.STS_ENDPOINT)
    ddb = FakeDDBClient([_item("ITEM#s#a1", "INPUT#v1#m1")])
    ddb.meta = Mock(endpoint_url=cleanup_materials.DDB_ENDPOINT)
    scheduler = Mock()
    scheduler.meta.endpoint_url = cleanup_materials.SCHEDULER_ENDPOINT
    scheduler.get_schedule.return_value = SCHEDULE
    session = Mock()
    session.client.side_effect = [sts, ddb, scheduler]
    monkeypatch.setattr(boto3.session, "Session", lambda **kwargs: session)
    code, data, _ = _run_cli(
        COMPLETED_DELETE + ["--completion-record", str(receipt)],
        at=COMPARISON_END,
        env={"AWS_PROFILE": "course-operator"},
    )
    assert code == 0 and data["counts"]["remaining"] == 0
    call = session.client.call_args
    assert call.args == ("scheduler",)
    assert call.kwargs["endpoint_url"] == "https://scheduler.us-east-1.amazonaws.com"
    assert call.kwargs["config"].ignore_configured_endpoint_urls is True
    scheduler.close.assert_called_once()


def test_unknown_rows_never_deleted_reported_and_fail_explicit_delete():
    at = datetime(2026, 12, 20, 18, 0, 0, tzinfo=JST)
    items = [
        _item("ITEM#s#valid", "INPUT#v1#m1"),
        _item("ITEM#s#u1", "INPUT#v1#u1", policy_id="unexpected-policy"),
        _item("OTHER#s#u2", "INPUT#v1#u2"),
        _item("ITEM#s#u3", "META#v1#u3"),
        _item("ITEM#s#u4", "INPUT#v1#u4", ttl=None),
        {
            "pk": {"S": "ITEM#s#u5"},
            "sk": {"S": "INPUT#v1#u5"},
            "policy_id": {"S": POLICY_ID},
            "expires_at": {"N": "123.5"},
            "ttl": {"N": "123"},
        },
    ]
    sts = FakeSTSClient()
    ddb = FakeDDBClient(items)

    code, data, raw = _run_cli(
        [
            "--account-id",
            ACCOUNT_ID,
            "--reason",
            "revoked",
            "--confirm-delete",
            POLICY_ID,
            "--collector-stopped",
        ],
        at=at,
        sts=sts,
        ddb=ddb,
    )

    assert code != 0
    assert data["status"] == "INCOMPLETE"
    assert data["outcome"] == "FOLLOW_UP_UNKNOWN_ROWS"
    assert data["counts"] == {
        "scanned": 6,
        "matched": 1,
        "eligible": 1,
        "unknown": 5,
        "deleted": 1,
        "failed": 0,
        "remaining": 5,
        "remaining_matched": 0,
        "remaining_eligible": 0,
        "remaining_unknown": 5,
    }
    assert len(ddb.delete_calls) == 1
    assert len(ddb.items) == 5
    for leaked in ("unexpected-policy", "OTHER#s#", "META#v1#", "ITEM#s#valid"):
        assert leaked not in raw


def test_conditional_failure_and_unprocessed_recount_never_succeed(caplog):
    at = datetime(2026, 12, 20, 18, 0, 0, tzinfo=JST)
    caplog.set_level(logging.DEBUG, logger="pjt03.entrypoints.cleanup_materials")

    sts = FakeSTSClient()
    ddb_cond = FakeDDBClient(
        [_item("ITEM#s#a1", "INPUT#v1#m1")],
        delete_error_for_keys={
            ("ITEM#s#a1", "INPUT#v1#m1"): ClientError(
                {"Error": {"Code": "ConditionalCheckFailedException", "Message": "SECRET_COND"}},
                "DeleteItem",
            )
        },
    )
    code_cond, data_cond, raw_cond = _run_cli(
        [
            "--account-id",
            ACCOUNT_ID,
            "--reason",
            "revoked",
            "--confirm-delete",
            POLICY_ID,
            "--collector-stopped",
        ],
        at=at,
        sts=sts,
        ddb=ddb_cond,
    )
    assert code_cond != 0
    assert data_cond["status"] == "FAILED"
    assert data_cond["outcome"] == "DELETE_FAILED"
    assert data_cond["counts"]["failed"] == 1
    assert data_cond["counts"]["remaining"] == 1
    assert "SECRET_COND" not in raw_cond
    assert "ConditionalCheckFailedException" not in raw_cond

    ddb_lingering = FakeDDBClient(
        [_item("ITEM#s#a1", "INPUT#v1#m1")],
        keep_keys_on_delete={("ITEM#s#a1", "INPUT#v1#m1")},
    )
    code_rem, data_rem, _ = _run_cli(
        [
            "--account-id",
            ACCOUNT_ID,
            "--reason",
            "revoked",
            "--confirm-delete",
            POLICY_ID,
            "--collector-stopped",
        ],
        at=at,
        sts=sts,
        ddb=ddb_lingering,
    )
    assert code_rem != 0
    assert data_rem["status"] == "INCOMPLETE"
    assert data_rem["outcome"] == "UNPROCESSED_ROWS"
    assert data_rem["counts"]["remaining"] == 1
    assert data_rem["counts"]["remaining_eligible"] == 1
    assert caplog.records == []


def stopped_function():
    return dict(
        FunctionArn=f"arn:aws:lambda:us-east-1:{ACCOUNT_ID}:function:pjt03-course-observe-collect",
        LastUpdateStatus="Successful",
        LastModified="2026-12-01T00:00:00+00:00",
        Environment={
            "Variables": dict(
                PJT03_PURPOSE="observe", PJT03_ENV="course", PJT03_FETCH_ENABLED="true"
            )
        },
    )


@pytest.mark.parametrize("case", ["schedule", "policy", "draining", "unverified"])
def test_no_cleanup_before_stopped(case):
    scheduler = Mock()
    scheduler.get_schedule.return_value = SCHEDULE | {
        "State": "ENABLED" if case == "schedule" else "DISABLED"
    }
    function = Mock()
    cfg = stopped_function()
    if case == "policy":
        cfg["Environment"]["Variables"]["PJT03_MATERIALS_POLICY"] = POLICY_ID
    if case == "draining":
        cfg["LastModified"] = "2026-12-20T17:48:00+09:00"
    if case == "unverified":
        cfg["Environment"] = {"Error": {}}
    function.get_function_configuration.return_value = cfg
    ddb = FakeDDBClient([_item("ITEM#s#a1", "INPUT#v1#m1")])
    code, data, _ = _run_cli(
        [
            "--account-id",
            ACCOUNT_ID,
            "--reason",
            "revoked",
            "--confirm-delete",
            POLICY_ID,
            "--collector-stopped",
        ],
        at=datetime(2026, 12, 20, 18, tzinfo=JST),
        sts=FakeSTSClient(),
        ddb=ddb,
        scheduler=scheduler,
        function=function,
    )
    assert code and data["outcome"] in ("COLLECTOR_UNVERIFIED", "SCHEDULE_NOT_STOPPED")
    assert len(ddb.items) == 1
