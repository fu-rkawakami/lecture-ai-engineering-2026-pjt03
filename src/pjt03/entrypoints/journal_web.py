"""No user-supplied file names, credentials, or query strings are logged."""

import base64
import json
import os
import re
from datetime import date, datetime

import boto3
from botocore.exceptions import ClientError

from pjt03.adapters.dynamo import Store, pack, unpack
from pjt03.common.clock import JST, Clock
from pjt03.common.config import digest
from pjt03.editorial.selection import ROOT
from pjt03.entrypoints.journal import DAYS, NAME, STOP, Sandbox, desk_for, minute
from pjt03.entrypoints.reader import _pairs, _policy, _query, list_query
from pjt03.reader.contract import ApiError, validate
from pjt03.reader.daily import DailyShelf
from pjt03.reader.service import Operation, Reader, Role


def response(status, value, mime="application/json", binary=False):
    return dict(
        statusCode=status,
        isBase64Encoded=binary,
        headers={
            "content-type": mime,
            "cache-control": "private, no-store",
            "referrer-policy": "no-referrer",
            "x-content-type-options": "nosniff",
            "x-frame-options": "DENY",
            "content-security-policy": _policy(
                value if binary and mime.startswith("text/html") else b""
            ).replace("connect-src 'self';", "connect-src 'self' " + os.environ["LOGIN"] + ";"),
        },
        body=base64.b64encode(value).decode() if binary else json.dumps(value, ensure_ascii=False),
    )


def asset(path):
    if path == "/owner.json":
        return response(200, dict(login=os.environ["LOGIN"], client=os.environ["CLIENT_ID"]))
    if path == "/":
        path = "/index.html"
    if not (
        path in ("/icon.svg", "/index.html")
        or re.fullmatch(r"/_next/static/[a-zA-Z0-9_./-]+\.(?:js|css|woff2)", path)
        and ".." not in path
    ):
        raise ApiError(404, "UNAVAILABLE")
    f = ROOT / "public" / path[1:]
    if not f.is_file():
        raise ApiError(404, "UNAVAILABLE")
    mime = {
        ".js": "text/javascript",
        ".css": "text/css",
        ".html": "text/html; charset=utf-8",
        ".woff2": "font/woff2",
        ".svg": "image/svg+xml",
    }
    return response(200, f.read_bytes(), mime[f.suffix], True)


def authorize(ctx):
    claims = ctx.get("authorizer", {}).get("jwt", {}).get("claims", {})
    if not (
        claims.get("token_use") == "access"
        and claims.get("client_id") == os.environ["CLIENT_ID"]
        and claims.get("sub") == os.environ["OWNER_SUB"]
        and claims.get("iss") == os.environ["ISSUER"]
        and "openid" in claims.get("scope", "").split()
    ):
        raise ApiError(403, "FORBIDDEN")


def api(client, clock, path, method, event):
    pointer = Store(client, Sandbox()).get("PUBLIC", "LATEST")
    if not pointer:
        raise ApiError(503, "NOT_READY")
    day = date.fromisoformat(pointer["day"])
    desk = desk_for(client, day, minute(DAYS[-1], 7))
    reader = Reader(DailyShelf(desk), clock, lambda: Role.READER)
    params = _query(event.get("rawQueryString", ""))
    if method == "GET" and path == "/api/v1/news":
        return reader.news(**list_query(params))
    detail = re.fullmatch(r"/api/v1/news/([a-f0-9]{64})", path)
    if method == "GET" and detail:
        data = reader.detail(detail[1], **params)
        if "operation" in data:
            key = data["operation"]["operation_id"]
            op = reader.issued_operation(key)
            client.put_item(
                TableName=NAME,
                Item=pack(
                    dict(
                        pk="OP",
                        sk=digest(key.encode()),
                        day=day.isoformat(),
                        entry=op.entry_id,
                        versions=op.versions,
                        expires_at=int(op.expires.timestamp()),
                    )
                ),
                ConditionExpression="attribute_not_exists(pk)",
            )
        return data
    answer = re.fullmatch(r"/api/v1/practice/([a-f0-9]{64})/answers", path)
    if method == "POST" and answer and not params:
        if event.get("isBase64Encoded") or len(event.get("body", "")) > 4096:
            raise ValueError
        body = json.loads(event["body"], object_pairs_hook=_pairs)
        validate("Submission", body, request=True)
        key = body["operation_id"]
        try:
            row = unpack(
                client.delete_item(
                    TableName=NAME,
                    Key=pack(dict(pk="OP", sk=digest(key.encode()))),
                    ConditionExpression="#day = :day AND expires_at > :now",
                    ExpressionAttributeNames={"#day": "day"},
                    ExpressionAttributeValues=pack(
                        {":day": day.isoformat(), ":now": int(clock.now().timestamp())}
                    ),
                    ReturnValues="ALL_OLD",
                )["Attributes"]
            )
        except ClientError as e:
            if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            raise ApiError(409, "OPERATION_EXPIRED") from None
        expires = datetime.fromtimestamp(row["expires_at"], JST)
        if row["day"] != day.isoformat() or expires <= clock.now():
            raise ApiError(409, "OPERATION_EXPIRED")
        reader.restore_operation(
            key, Operation(row["entry"], tuple(row["versions"]), expires, Role.READER)
        )
        return reader.answer(answer[1], body)
    raise ApiError(404, "UNAVAILABLE")


def handler(event, context):
    try:
        ctx = event["requestContext"]
        if ctx.get("apiId") != os.environ["API_ID"] or datetime.now(JST) >= STOP:
            raise ApiError(403, "FORBIDDEN")
        path, method = event["rawPath"], ctx["http"]["method"]
        if path.startswith("/api/"):
            authorize(ctx)
            return response(200, api(boto3.client("dynamodb"), Clock(), path, method, event))
        if method == "GET":
            return asset(path)
        raise ApiError(404, "UNAVAILABLE")
    except ApiError as e:
        return response(e.status, dict(code=e.code))
    except ValueError, KeyError, TypeError:
        return response(400, dict(code="INVALID_INPUT"))
    except Exception:
        return response(503, dict(code="UNAVAILABLE"))
