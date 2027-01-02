"""One DynamoDB write path for fixtures, DynamoDB Local and future deployment."""

import re
from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import boto3
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import ClientError

from pjt03.adapters.aws import short_request_config
from pjt03.common.config import (
    LOCAL_ENDPOINT,
    ConfigError,
    DailyLedger,
    Hold,
    OperationsLedger,
    PilotLedger,
    Settings,
)

type Row = dict[str, Any]
SER = TypeSerializer()
DES = TypeDeserializer()


class Conflict(Exception):
    """The transaction lost a race. Re-read the RUN on the next wake-up."""


def _decode(obj):
    if isinstance(obj, Decimal):
        if obj != int(obj):
            raise ValueError("non-integral database number")
        return int(obj)
    if isinstance(obj, dict):
        return {k: _decode(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_decode(x) for x in obj]
    return obj


def pack(row: Row) -> dict:
    return {k: SER.serialize(v) for k, v in row.items() if v is not None}


def unpack(row: dict) -> Row:
    return _decode({k: DES.deserialize(v) for k, v in row.items()})


def test_client(endpoint: str | None = None):
    """Only used inside mock_aws() or with an explicit loopback URL."""
    if endpoint not in (None, LOCAL_ENDPOINT):
        raise ConfigError()
    return _local_client(endpoint)


def observation_client(settings: Settings):
    """No ambient AWS credentials and no fallback to a cloud URL."""
    if settings != Settings("local", "observe", LOCAL_ENDPOINT, True, True):
        raise ConfigError("PURPOSE_DENIED")
    return _local_client(LOCAL_ENDPOINT)


def _local_client(endpoint):
    return boto3.session.Session().client(
        "dynamodb",
        region_name="us-east-1",
        endpoint_url=endpoint,
        aws_access_key_id="fixture",
        aws_secret_access_key="fixture",
        config=short_request_config(),
    )


def create_fixture_table(client, name: str) -> None:
    if not name.startswith("pjt03-local-"):
        raise ConfigError("PURPOSE_DENIED")
    client.create_table(
        TableName=name,
        KeySchema=[
            {"AttributeName": "pk", "KeyType": "HASH"},
            {"AttributeName": "sk", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[{"AttributeName": key, "AttributeType": "S"} for key in ("pk", "sk")],
        BillingMode="PAY_PER_REQUEST",
    )


class Store:
    def __init__(
        self,
        client,
        settings: Settings | PilotLedger | DailyLedger | OperationsLedger,
        *,
        test_id: UUID | None = None,
    ):
        if (
            settings.env == "local"
            and settings.fetch_enabled
            and client.meta.endpoint_url != LOCAL_ENDPOINT
        ):
            raise ConfigError("PURPOSE_DENIED")
        self.client = client
        self.settings = settings
        self.table = settings.table
        if test_id is not None:
            if settings.env != "local" or settings.fetch_enabled:
                raise ConfigError("PURPOSE_DENIED")
            self.table += "-test-" + test_id.hex

    def partition(self, pk: str) -> str:
        if isinstance(self.settings, OperationsLedger):
            if pk.startswith("PROBE_DAY#"):
                return pk
            if self.settings.purpose == "daily":
                if pk.startswith("DAILY#PROBE_DAY#"):
                    return pk
                return "DAILY#" + pk
            if pk.startswith("DAILY#"):
                raise ConfigError("PURPOSE_DENIED")
        return pk

    def key(self, pk: str, sk: str) -> dict:
        """The stored key of one row. Every request for a single row names it this way."""
        return pack({"pk": self.partition(pk), "sk": sk})

    def _condition(self, pk: str, sk: str, expression: str, **values) -> dict:
        key = dict(TableName=self.table, Key=self.key(pk, sk))
        return {"ConditionCheck": dict(key, ConditionExpression=expression, **values)}

    def expect(self, pk: str, sk: str, revision: int) -> dict:
        """A transaction item that holds only while the row is at this revision."""
        if type(revision) is not int:
            raise Hold("STORE_CONFLICT")  # A row that lost its revision is not a missing row.
        return self._condition(
            pk,
            sk,
            "#rev = :rev",
            ExpressionAttributeNames={"#rev": "revision"},
            ExpressionAttributeValues=pack({":rev": revision}),
        )

    def absent(self, pk: str, sk: str, field: str = "pk") -> dict:
        """A transaction item that holds only while there is no such row, or no such field on it."""
        return self._condition(pk, sk, f"attribute_not_exists({field})")

    def get(self, pk: str, sk: str) -> Row:
        response = self.client.get_item(
            TableName=self.table,
            Key=self.key(pk, sk),
            ConsistentRead=True,
        )
        return dict(unpack(response["Item"]), pk=pk) if response.get("Item") else {}

    def query(self, pk: str, prefix: str):
        args = {
            "TableName": self.table,
            "ConsistentRead": True,
            "KeyConditionExpression": "pk = :pk AND begins_with(sk, :prefix)",
            "ExpressionAttributeValues": pack({":pk": self.partition(pk), ":prefix": prefix}),
        }
        if not prefix:
            args.update(
                KeyConditionExpression="pk = :pk",
                ExpressionAttributeValues=pack({":pk": self.partition(pk)}),
            )
        for item in self._query_items(args):
            yield dict(unpack(item), pk=pk)

    def _query_items(self, args):
        while True:
            response = self.client.query(**args)
            yield from response["Items"]
            if not response.get("LastEvaluatedKey"):
                return
            args["ExclusiveStartKey"] = response["LastEvaluatedKey"]

    def recent_days(self, pk: str, latest: date, count: int):
        """Read a short ISO date range, newest first. Decode only requested days."""
        days = [(latest - timedelta(days=i)).isoformat() for i in range(count)]
        partition = self.partition(pk)
        args = {
            "TableName": self.table,
            "ConsistentRead": True,
            "KeyConditionExpression": "pk = :pk AND sk BETWEEN :first AND :last",
            "ExpressionAttributeValues": pack(
                {":pk": partition, ":first": days[-1], ":last": days[0]}
            ),
        }
        found = {}
        for item in self._query_items(args):
            key = item["sk"]["S"]
            if item["pk"]["S"] != partition or key in found:
                raise Conflict
            if key in days:
                found[key] = item
        for day in days:
            if day in found:
                yield dict(unpack(found[day]), pk=pk)

    def _early_expiry(self):
        from pjt03.daily.early import STOP

        return int(STOP.timestamp())

    def _extra_checks(self):
        return []

    def _build_actions(
        self,
        *rows: Row,
        guard: tuple[str, int] | None = None,
        active_grant: str | None = None,
        setup_revision: int | None = None,
        unchanged: tuple[tuple[str, str, int | None], ...] = (),
        view: str | None = None,
        mutate_rows: bool = False,
    ) -> list[dict]:
        actions = []
        if active_grant is not None:
            actions.append(
                {
                    "ConditionCheck": {
                        "TableName": self.table,
                        "Key": self.key("SETUP", "READY"),
                        "ConditionExpression": "#g = :g AND #p = :p AND attribute_not_exists(#r) AND attribute_not_exists(paused)",
                        "ExpressionAttributeNames": {
                            "#g": "grant",
                            "#p": "purpose",
                            "#r": "revoked",
                        },
                        "ExpressionAttributeValues": pack(
                            {":g": active_grant, ":p": self.settings.purpose}
                        ),
                    }
                }
            )
        if setup_revision is not None:
            if not active_grant or type(setup_revision) is not int:
                raise ValueError("missing grant revision")
            check = actions[0]["ConditionCheck"]
            check["ConditionExpression"] += " AND #setup_rev = :setup_rev"
            check["ExpressionAttributeNames"]["#setup_rev"] = "revision"
            check["ExpressionAttributeValues"].update(pack({":setup_rev": setup_revision}))
        for pk, sk, revision in unchanged:
            actions.append(
                self.absent(pk, sk) if revision is None else self.expect(pk, sk, revision)
            )
        for index, row in enumerate(rows):
            rev = row.get("revision", 0)
            target_row = row if mutate_rows else dict(row)
            if self.settings.purpose == "early" and (
                target_row["pk"] in ("NEWS", "REVIEW", "INSPECTION")
                or target_row["pk"].startswith("DECISION#")
            ):
                limit = self._early_expiry()
                if limit is not None:
                    target_row["expires_at"] = min(target_row.get("expires_at", limit), limit)
            put = {
                "TableName": self.table,
                "Item": pack(
                    dict(target_row, pk=self.partition(target_row["pk"]), revision=rev + 1)
                ),
            }
            if rev:
                put.update(
                    ConditionExpression="#rev = :rev",
                    ExpressionAttributeNames={"#rev": "revision"},
                    ExpressionAttributeValues=pack({":rev": rev}),
                )
            else:
                put["ConditionExpression"] = "attribute_not_exists(pk)"
            if guard is not None and index == 0:
                if not rev or not target_row["sk"].startswith("RUN#"):
                    raise ValueError("missing run revision")
                owner, now = guard
                put["ConditionExpression"] += " AND #who = :who AND lease_until > :now"
                put["ExpressionAttributeNames"]["#who"] = "owner"
                put["ExpressionAttributeValues"].update(pack({":who": owner, ":now": now}))
            actions.append({"Put": put})
        if view is not None:
            actions.append(self._one_more_view(view))
        actions.extend(self._extra_checks())
        return actions

    def plan_commit(self, *rows: Row, **conditions) -> list[dict]:
        """Build the exact TransactItems list without writing or mutating any row."""
        return self._build_actions(*rows, **conditions, mutate_rows=False)

    def commit(
        self,
        *rows: Row,
        guard: tuple[str, int] | None = None,
        active_grant: str | None = None,
        setup_revision: int | None = None,
        unchanged: tuple[tuple[str, str, int | None], ...] = (),
        view: str | None = None,
        before_send: Callable[[], None] | None = None,
    ) -> None:
        """Use the previous revision of every changed row as a compare-and-swap.
        Unchanged rows must match the supplied revision, or be absent for None.
        For an owned operation the first item is RUN. It also checks owner and expiry
        inside that same Put, including when a worker releases its lease.
        `view` names the STATS row whose views are raised by one.
        `before_send` runs after every other read and check. If it raises, nothing is sent.
        """
        actions = self._build_actions(
            *rows,
            guard=guard,
            active_grant=active_grant,
            setup_revision=setup_revision,
            unchanged=unchanged,
            view=view,
            mutate_rows=True,
        )
        if before_send is None:
            self._transact(actions)
        else:
            self._transact(actions, before_send)
        for row in rows:
            row["revision"] = row.get("revision", 0) + 1

    def _one_more_view(self, sk: str) -> dict:
        """Plain `ADD` requests may still be raising this number without a revision.

        So the number that was read is a condition too. Everything else stays as it is stored.
        """
        key = self.key("STATS", sk)
        read = self.client.get_item(TableName=self.table, Key=key, ConsistentRead=True)
        item = read.get("Item")
        if item is None:
            first = key | pack(dict(views=1, revision=1))
            missing = "attribute_not_exists(pk)"
            return {"Put": dict(TableName=self.table, Item=first, ConditionExpression=missing)}
        values = {":" + name: item[name] for name in ("views", "revision") if name in item}
        if "views" not in item or any(
            not re.fullmatch("[1-9][0-9]*", value.get("N", "")) for value in values.values()
        ):
            raise Hold("STORE_CONFLICT")
        views, revision = (
            int(values[":" + name]["N"]) if name in item else 0 for name in ("views", "revision")
        )
        same = "#revision = :revision" if revision else "attribute_not_exists(#revision)"
        return {
            "Put": {
                "TableName": self.table,
                "Item": item | pack(dict(views=views + 1, revision=revision + 1)),
                "ConditionExpression": "#views = :views AND " + same,
                "ExpressionAttributeNames": {"#views": "views", "#revision": "revision"},
                "ExpressionAttributeValues": values,
            }
        }

    def _transact(self, actions, before_send=None):
        if before_send is not None:
            before_send()
        try:
            self.client.transact_write_items(TransactItems=actions)
        except ClientError as exc:
            code = exc.response["Error"]["Code"]
            reasons = {r.get("Code") for r in exc.response.get("CancellationReasons", [])} - {
                "None",
                None,
            }
            if code in ("TransactionConflictException", "ConditionalCheckFailedException") or (
                code == "TransactionCanceledException"
                and reasons
                and reasons <= {"ConditionalCheckFailed", "TransactionConflict"}
            ):
                raise Conflict from None
            raise

    def erase(self, kind: str, request: dict) -> None:
        """Send one conditional Delete or Update. Raise Conflict if the row has changed."""
        send = self.client.delete_item if kind == "Delete" else self.client.update_item
        try:
            send(**request)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            raise Conflict from None
