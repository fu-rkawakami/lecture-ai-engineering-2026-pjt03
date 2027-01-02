"""Gateway v2 adapters. Verify origin of authorization, then route by workload."""

import json
import os
import re
from contextlib import closing
from datetime import datetime
from functools import partial
from random import uniform
from time import sleep
from types import SimpleNamespace

from pjt03.adapters.dynamo import Conflict, Store, pack
from pjt03.common.clock import JST, Clock, closed
from pjt03.common.config import digest, encoded
from pjt03.daily.desk import Desk
from pjt03.daily.read_model import ReadModelArticle, read_guards
from pjt03.editorial.selection import Hold
from pjt03.entrypoints.journal_web import asset, response
from pjt03.entrypoints.reader import _pairs, _query, list_query
from pjt03.evaluation import WEB_DAYS
from pjt03.operations import console, interests, trial
from pjt03.operations.owner_window import enabled
from pjt03.operations.releases import last_second
from pjt03.operations.runtime import active, client, deadline, ends_at, ledger, served
from pjt03.reader.contract import ApiError, validate, validate_query
from pjt03.reader.daily import DailyShelf
from pjt03.reader.service import Operation, Reader, Role

TRIES = 8  # Readers who save at the same moment take turns.


def deny():
    raise ApiError(403, "FORBIDDEN")


def identity(store, ctx):
    claims = ctx.get("authorizer", {}).get("jwt", {}).get("claims", {})
    sid = claims.get("sub")
    if not (
        isinstance(sid, str)
        and sid.strip()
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
        Key=store.key("STATS", day + "#" + article),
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


def _public(desk, key):
    """The public article and the stored row it was made from, in one read."""
    try:
        # Only December's closed desk is another type. Its owner features have no article row.
        if type(desk) is not Desk and (item := desk.detail(key)).get("private_feature"):
            return item, None
        return desk.publication(key)
    except Hold:
        raise ApiError(404, "UNAVAILABLE") from None


def _public_first(desk, key, respond):
    try:
        return respond()
    except ApiError as exc:
        if exc.status == 409:
            _public(desk, key)  # An article that is gone comes first.
        raise


def _read_once(desk, clock, subject, role, key):
    """One stored article, a reader limited to it, and what must still hold when it is returned."""
    store = desk.store
    # Read the settings before the article that relies on them. Saving at these revisions
    # then proves that the article was public, as it was read, until that very moment.
    binding = store.get("SETUP", "READY")
    unchanged = ()
    if role == "reader" and store.settings.purpose == "daily":
        if trial.enrolled(store, subject):
            deny()
        unchanged += ((trial.CONFIG, trial._id(subject), None),)
    item, news = _public(desk, key)
    unchanged += read_guards(store, key, news)
    reader = Reader(DailyShelf(SimpleNamespace(detail=lambda _: item)), clock, lambda: Role.READER)
    conditions = dict(
        active_grant=desk.permit.grant, setup_revision=binding["revision"], unchanged=unchanged
    )
    last = partial(last_second, desk, binding, news)
    return item, reader, conditions, last, partial(_still_open, desk, clock, binding, news)


def _still_open(desk, clock, binding, news, receipt=None):
    """Refuse once a receipt or the article it belongs to has ended, in real time.

    An end changes no stored row, so no condition of a write can notice it. This reads nothing.
    """
    now = clock.now()
    if isinstance(news, ReadModelArticle):
        limit = last_second(desk, binding, news)
        if receipt is not None:
            limit = min(receipt["expires_at"], limit)
        binding_ok = (
            isinstance(binding, dict)
            and binding.get("grant") == desk.permit.grant
            and binding.get("purpose") == desk.permit.purpose
            and "paused" not in binding
            and "revoked" not in binding
            and not closed(now, binding.get("until"))
        )
        if (
            int(now.timestamp()) >= limit
            or closed(now, desk.permit.until, ends_at(desk.store))
            or not binding_ok
        ):
            raise ApiError(409, "OPERATION_EXPIRED")
        return
    ended = receipt is not None and int(now.timestamp()) >= min(
        receipt["expires_at"], last_second(desk, binding, news)
    )
    if (
        ended
        or closed(now, desk.permit.until, ends_at(desk.store))
        or (news is not None and not desk.readable(news, binding))
    ):
        raise ApiError(409, "OPERATION_EXPIRED")


def _receipt(desk, subject, secret):
    """The key of one operation. Once the ledger is pinned, it also names the run and its readers.

    Only the server knows that target. After a change of the run, an old operation is not found.
    """
    parts = [subject, secret]
    if desk.target:
        parts.append(desk.target)
    return digest(encoded(parts))


def _wait(attempt):
    """Spread out the readers who lost one race together. After the last try, give up instead."""
    if attempt + 1 == TRIES:
        raise Conflict from None
    sleep(uniform(0, min(0.64, 0.04 * 2**attempt)))


def _detail(desk, clock, subject, role, key, params):
    """Return an article only together with its receipt and its view, or with neither."""
    store = desk.store
    for attempt in range(TRIES):
        view = desk.now().date().isoformat() + "#" + key if role == "reader" else None
        _, reader, conditions, last, still_open = _read_once(desk, clock, subject, role, key)
        data = reader.detail(key, **params)
        receipts = []
        if op := data.get("operation"):
            secret = op["operation_id"]
            issue = reader.issued_operation(secret)
            expires_at = min(int(issue.expires.timestamp()), last())
            op["operation_expires_at"] = datetime.fromtimestamp(expires_at, JST).isoformat()
            receipts = [
                dict(
                    pk="OP",
                    sk=_receipt(desk, subject, secret),
                    entry=key,
                    versions=list(issue.versions),
                    expires_at=expires_at,
                )
            ]
        _public(desk, key)
        still_open = partial(still_open, *receipts)
        try:
            store.commit(*receipts, **conditions, view=view, before_send=still_open)
        except Conflict:
            _wait(attempt)
            continue
        still_open()  # Once sent, a view stays counted. The article is still withheld.
        return data


def _answer(desk, clock, subject, role, question, body):
    """Grade one stored article, and return the result only if it held until the last moment."""
    store = desk.store
    entry, key = body["entry_id"], body["operation_id"]
    receipt = _receipt(desk, subject, key)
    for attempt in range(TRIES):
        bucket = desk.now().date().isoformat() + "#ANSWERS#"
        item, reader, conditions, _, still_open = _read_once(desk, clock, subject, role, entry)
        row = store.get("OP", receipt)
        if not row:
            raise ApiError(409, "OPERATION_EXPIRED")
        still_open = partial(still_open, row)
        still_open()
        expires = datetime.fromtimestamp(row["expires_at"], JST)
        reader.restore_operation(
            key, Operation(row["entry"], tuple(row["versions"]), expires, Role.READER)
        )
        result = reader.answer(question, body)
        _public(desk, entry)
        used = row.get("used", False)
        updates = []
        if used:
            # Nothing to save. The same conditions decide whether the result may be returned.
            conditions["unchanged"] += (("OP", receipt, row["revision"]),)
        else:
            updates.append(dict(row, used=True))
            if role == "reader":
                topic = bucket + item["topic"]
                total = store.get("STATS", topic) or dict(pk="STATS", sk=topic, answers=0)
                total["answers"] += 1
                updates.append(total)
        try:
            # Keep the receipt and its anonymous count together, even on a lost response.
            store.commit(*updates, **conditions, before_send=still_open)
        except Conflict:
            _wait(attempt)
            continue
        still_open()  # Once sent, an answer stays counted. Its result is still withheld.
        return dict(result, already_counted=used)


def reader_route(
    desk,
    clock,
    subject,
    role,
    method,
    path,
    params,
    event,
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
            count(store, date, "LIST", "lists")
        return result
    interest = re.fullmatch(r"news/([a-f0-9]{64})/interest", path)
    if interest and method in ("GET", "POST"):
        if role != "reader":
            deny()
        if method == "GET":
            validate_query("/news/{entry_id}/interest", params)
            if "entry_version" not in params:
                raise ApiError(400, "INVALID_INPUT")
            body = params
        else:
            if params:
                raise ApiError(400, "INVALID_INPUT")
            body = request_body(event, 1024)
            validate("InterestRequest", body, request=True)
        return interests.state(desk, clock, subject, interest[1], **body)
    detail = re.fullmatch(r"news/([a-f0-9]{64})", path)
    if method == "GET" and detail:
        key = detail[1]
        if role == "monitor":
            return reader.detail(key, **params)
        validate_query("/news/{entry_id}", params)
        return _public_first(desk, key, partial(_detail, desk, clock, subject, role, key, params))
    question = re.fullmatch(r"practice/([a-f0-9]{64})/answers", path)
    if method == "POST" and question and not params and role != "monitor":
        body = request_body(event, 4096)
        validate("Submission", body, request=True)
        send = partial(_answer, desk, clock, subject, role, question[1], body)
        return _public_first(desk, body["entry_id"], send)
    raise ApiError(404, "UNAVAILABLE")


def dispatch(store, clock, event, operator=False):
    ctx = event["requestContext"]
    path = event["rawPath"]
    method = ctx["http"]["method"]
    manual_only = store.settings.purpose == "early"
    if (
        ctx["apiId"] != os.environ["API_ID"]
        # December's own screens are closed. Only an enabled manual run answers here.
        or (not enabled() if manual_only else closed(clock.now(), deadline()))
        or not served(store, ledger())
    ):
        deny()
    query = _query(event.get("rawQueryString", ""))
    if not operator and not manual_only and path.startswith("/api/probe/"):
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
    if manual_only:
        from pjt03.operations import shared_api

        return shared_api.route(store, clock, sid, operator, method, path, query, event)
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
            return route(store, clock, path.removeprefix("/api/admin/pilot/"), method, query, body)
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
        return dict(role=role)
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
