"""Gateway v2 adapters. Verify origin of authorization, then route by workload."""

import json
import os
import re
from contextlib import closing
from datetime import datetime

from pjt03.adapters.dynamo import Conflict, Store, pack
from pjt03.common.clock import JST, Clock, millis, utc
from pjt03.common.config import PreviewArchive, digest, encoded
from pjt03.daily.desk import Desk
from pjt03.editorial.selection import Hold
from pjt03.entrypoints.journal_web import asset, response
from pjt03.entrypoints.reader import _pairs, _query, list_query
from pjt03.evaluation import WEB_DAYS
from pjt03.operations import console, trial
from pjt03.operations.owner_window import Window, deadline_for, session_deadline_utc, window
from pjt03.operations.runtime import active, client, deadline, ledger
from pjt03.reader.contract import ApiError, validate
from pjt03.reader.daily import DailyShelf
from pjt03.reader.service import Operation, Reader, Role


def deny():
    raise ApiError(403, "FORBIDDEN")


def identity(store, ctx):
    claims = ctx.get("authorizer", {}).get("jwt", {}).get("claims", {})
    sid = claims.get("sub")
    if not (
        sid
        and claims.get("token_use") == "access"
        and claims.get("client_id") == os.environ["CLIENT_ID"]
        and claims.get("iss") == os.environ["ISSUER"]
        and "openid" in claims.get("scope", "").split()
    ):
        deny()
    if sid == os.environ["OWNER_SUB"]:
        return sid, "operator"
    if store.settings.purpose == "early":
        deny()
    if trial.enrolled(store, sid):
        return sid, "trial"
    groups = claims.get("cognito:groups", [])
    if isinstance(groups, str):
        groups = re.split(r'[\s,"\[\]]+', groups)
    if isinstance(groups, list) and "readers" in groups:
        return sid, "reader"
    deny()


def request_body(event, limit):
    body = event["body"]
    if (
        event.get("isBase64Encoded")
        or not isinstance(body, str)
        or len(body.encode()) > limit
        or event["headers"].get("content-type", "").split(";")[0].strip() != "application/json"
    ):
        raise ValueError

    def invalid(_):
        raise ValueError

    data = json.loads(body, object_pairs_hook=_pairs, parse_constant=invalid)
    if type(data) is not dict:
        raise ValueError
    return data


def count(store, day, article, metric):
    store.client.update_item(
        TableName=store.table,
        Key=pack(dict(pk=store.partition("STATS"), sk=day + "#" + article)),
        UpdateExpression="ADD #metric :one",
        ExpressionAttributeNames={"#metric": metric},
        ExpressionAttributeValues=pack({":one": 1}),
    )


def browse(store, clock, subject, role, method, path, params, event):
    now = clock.now().astimezone(JST)
    permit = active(store, now)
    if role == "operator" and store.settings.purpose == "early":
        from pjt03.operations.products import PublishedDesk

        desk = PublishedDesk(store, clock, permit, subject)
    else:
        desk = Desk(store, clock, permit)
    return reader_route(desk, clock, subject, role, method, path, params, event)


def reader_route(
    desk,
    clock,
    subject,
    role,
    method,
    path,
    params,
    event,
    *,
    count_metric=count,
    receipt_limit=None,
):
    """The desk dates editions and metrics. The request clock expires answer receipts."""
    store = desk.store
    date = desk.now().date().isoformat()
    reader = Reader(
        DailyShelf(desk), clock, lambda: Role.MONITOR if role == "monitor" else Role.READER
    )
    if method == "GET" and path == "news":
        result = reader.news(**list_query(params))
        if role == "reader" and store.settings.purpose == "daily" and date in WEB_DAYS:
            count_metric(store, date, "LIST", "lists")
        return result
    detail = re.fullmatch(r"news/([a-f0-9]{64})", path)
    if method == "GET" and detail:
        key = detail[1]
        if desk.is_published_view_only(key):
            detail_reader = Reader(
                DailyShelf(desk, published_view=True), clock, lambda: Role.MONITOR
            )
        else:
            detail_reader = Reader(
                DailyShelf(desk, published_view=False),
                clock,
                lambda: Role.MONITOR if role == "monitor" else Role.READER,
            )
        data = detail_reader.detail(key, **params)
        if role == "monitor":
            return data
        if op := data.get("operation"):
            secret = op["operation_id"]
            issue = detail_reader.issued_operation(secret)
            if window(store) is not None:
                session_end = session_deadline_utc(store)
                expires_at = min(millis(issue.expires), millis(session_end)) // 1000
            else:
                expires_at = (
                    min(millis(issue.expires), desk.permit.until, deadline_for(store, deadline()))
                    // 1000
                )
            if receipt_limit is not None:
                expires_at = min(expires_at, receipt_limit)
            if expires_at <= int(clock.now().timestamp()):
                raise ApiError(409, "OPERATION_EXPIRED")
            op["operation_expires_at"] = datetime.fromtimestamp(expires_at, JST).isoformat()
            store.commit(
                dict(
                    pk="OP",
                    sk=digest(encoded([subject, secret])),
                    entry=key,
                    versions=list(issue.versions),
                    expires_at=expires_at,
                )
            )
        if role == "reader":
            count_metric(store, date, key, "views")
        return data
    question = re.fullmatch(r"practice/([a-f0-9]{64})/answers", path)
    if method == "POST" and question and not params and role != "monitor":
        body = request_body(event, 4096)
        validate("Submission", body, request=True)
        key = body["operation_id"]
        receipt = digest(encoded([subject, key]))
        for _ in range(3):
            row = store.get("OP", receipt)
            if not row or int(clock.now().timestamp()) >= row["expires_at"]:
                raise ApiError(409, "OPERATION_EXPIRED")
            if desk.is_published_view_only(row["entry"]):
                raise ApiError(404, "UNAVAILABLE")
            expires = datetime.fromtimestamp(row["expires_at"], JST)
            answer_reader = Reader(
                DailyShelf(desk, published_view=False), clock, lambda: Role.READER
            )
            answer_reader.restore_operation(
                key, Operation(row["entry"], tuple(row["versions"]), expires, Role.READER)
            )
            result = answer_reader.answer(question[1], body)
            if row.get("used"):
                return dict(result, already_counted=True)
            row["used"] = True
            updates = [row]
            if role == "reader":
                topic = desk.detail(row["entry"], allow_published_view=False)["topic"]
                bucket = date + "#ANSWERS#" + topic
                total = store.get("STATS", bucket) or dict(pk="STATS", sk=bucket, answers=0)
                total["answers"] += 1
                updates.append(total)
            try:
                # Keep the receipt and its anonymous count together, even on a lost response.
                store.commit(*updates, active_grant=desk.permit.grant)
                return result
            except Conflict:
                continue
        raise Conflict
    raise ApiError(404, "UNAVAILABLE")


def dispatch(store, clock, event, operator=False):
    ctx = event["requestContext"]
    path = event["rawPath"]
    method = ctx["http"]["method"]
    # An IAM probe always uses its original store and deadline.
    owner_only = bool(os.environ.get("OWNER_WINDOW_ID")) and not path.startswith("/api/probe/")
    if owner_only:
        store = Window(store)
        try:
            session_end = session_deadline_utc(store)
        except Hold:
            deny()
        expired = utc(clock.now()) >= session_end
    else:
        expired = millis(clock.now()) >= deadline()
    if (
        ctx["apiId"] != os.environ["API_ID"]
        or expired
        or store.settings != ledger()
        or store.table != store.settings.table
    ):
        deny()
    query = _query(event.get("rawQueryString", ""))
    if not operator and path.startswith("/api/probe/"):
        prefix = f"arn:aws:sts::{os.environ['ACCOUNT_ID']}:assumed-role/{os.environ['PROBE_ROLE']}/"
        arn = ctx.get("authorizer", {}).get("iam", {}).get("userArn", "")
        if method != "GET" or not arn.startswith(prefix) or not arn[len(prefix) :]:
            deny()
        return browse(
            store, clock, "", "monitor", method, path.removeprefix("/api/probe/"), query, event
        )
    sid, role = identity(store, ctx)
    if operator and path in ("/api/admin/release/proposals", "/api/admin/release/revisions"):
        headers = event.get("headers", {})
        origin = headers.get("origin")
        host = ctx.get("domainName")
        if (
            role != "operator"
            or (origin is not None and (not host or origin != "https://" + host))
            or headers.get("sec-fetch-site") == "cross-site"
        ):
            deny()
    if role == "operator" and store.settings.purpose == "early":
        from pjt03.operations.manual import current

        run = current(store, clock, sid)
        if owner_only and (not run or run.marker.get("shared_daily") is not True):
            deny()
        if run and run.marker.get("shared_daily") is True:
            from pjt03.operations import shared_api

            return shared_api.route(run, sid, operator, method, path, query, event)
        if run:
            from pjt03.operations import manual_review

            if (
                operator
                and not query
                and method == "POST"
                and path == "/api/admin/products/decision"
            ):
                return manual_review.decide(run, request_body(event, 2048))
            if method != "GET":
                deny()
            if operator and not query:
                if path == "/api/admin/desk":
                    return run.dashboard()
                if path == "/api/admin/products/desk":
                    return manual_review.batch(run)
            if not operator and path == "/api/v1/session" and not query:
                return dict(role=role, private_features=True, manual_day=run.day.isoformat())
            if not operator:
                reader = Reader(DailyShelf(run.desk()), clock, lambda: Role.MONITOR)
                if path == "/api/v1/news":
                    result = reader.news(**list_query(query))
                elif detail := re.fullmatch(r"/api/v1/news/([a-f0-9]{64})", path):
                    result = reader.detail(detail[1], **query)
                else:
                    raise ApiError(404, "UNAVAILABLE")
                run.check()
                return result
            raise ApiError(404, "UNAVAILABLE")
    if operator:
        if sid != os.environ["OWNER_SUB"] or role != "operator":
            deny()
        if path.startswith("/api/admin/products/") and not query:
            from pjt03.operations.products import route as products

            data = request_body(event, 2048) if method == "POST" else {}
            return products(
                store, clock, sid, method, path.removeprefix("/api/admin/products/"), data
            )
        if path.startswith("/api/admin/pilot/"):
            from pjt03.operations.preview import route

            body = request_body(event, 24000) if method == "POST" else {}
            archive = (
                Store(store.client, PreviewArchive())
                if store.settings.purpose == "early"
                else store
            )
            return route(
                archive, clock, path.removeprefix("/api/admin/pilot/"), method, query, body
            )
        if query or not path.startswith("/api/admin/"):
            deny()
        name = path.removeprefix("/api/admin/")
        limit = {"trial": 300_000, "setup": 3_000_000}.get(name, 24_000)
        data = request_body(event, limit) if method == "POST" else {}
        return console.route(store, clock, name, method, data)
    if not path.startswith("/api/v1/"):
        deny()
    name = path.removeprefix("/api/v1/")
    if name == "session" and method == "GET" and not query:
        return (
            dict(role=role, private_features=True)
            if role == "operator" and store.settings.purpose == "early"
            else dict(role=role)
        )
    if role == "trial":
        if not query and (method, name) == ("GET", "trial"):
            return trial.step(store, clock, sid)
        if not query and (method, name) == ("POST", "trial/withdraw"):
            if request_body(event, 64):
                raise ApiError(400, "INVALID_INPUT")
            return trial.withdraw(store, clock, sid)
        if not query and (method, name) == ("POST", "trial/responses"):
            return trial.step(store, clock, sid, request_body(event, 8192))
        deny()
    if name == "trial" or name.startswith("trial/"):
        deny()
    return browse(store, clock, sid, role, method, name, query, event)


def handle(event, operator):
    try:
        if (
            not operator
            and event["requestContext"]["http"]["method"] == "GET"
            and not event["rawPath"].startswith("/api/")
        ):
            return asset(event["rawPath"])
        with closing(client("dynamodb")) as db:
            result = dispatch(Store(db, ledger()), Clock(), event, operator)
        from pjt03.operations.correction import Queued

        return response(202 if isinstance(result, Queued) else 200, result)
    except ApiError as exc:
        return response(exc.status, dict(code=exc.code))
    except Hold, Conflict:
        return response(409, dict(code="CHECK_REQUIRED"))
    except ValueError, KeyError, TypeError, RecursionError, OverflowError, AttributeError:
        return response(400, dict(code="INVALID_INPUT"))
    except Exception:
        return response(503, dict(code="UNAVAILABLE"))


def web(event, context):
    return handle(event, False)


def admin(event, context):
    return handle(event, True)
