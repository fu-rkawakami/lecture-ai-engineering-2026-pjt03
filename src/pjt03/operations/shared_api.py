"""Owner rehearsal of the daily desk and reader, using only the current run's ledger."""

from datetime import datetime

from pjt03.adapters.dynamo import Conflict
from pjt03.common.clock import JST
from pjt03.daily.desk import Desk
from pjt03.operations import api, console, manual
from pjt03.operations.owner_window import Window
from pjt03.operations.shared_run import session


def _count(store, day, article, metric):
    # Use the scoped store's revision checks. A direct UpdateItem would bypass isolation.
    key = day + "#" + article
    for _ in range(3):
        row = store.get("STATS", key) or dict(pk="STATS", sk=key)
        row[metric] = row.get(metric, 0) + 1
        try:
            store.commit(row)
            return
        except Conflict:
            continue
    raise Conflict


def _admin(store, clock, method, path, query, event, flags, *, server_clock):
    if query or not path.startswith("/api/admin/"):
        api.deny()
    name = path.removeprefix("/api/admin/")
    if method == "GET":
        if name == "desk":
            result = console.dashboard(
                store, clock, shared_start=manual.START, server_clock=server_clock
            )
            if "settings_snapshot" not in result:
                raise api.ApiError(409, "UNAVAILABLE")
            return dict(result, control=None, **flags)
        if name == "costs":
            return console.route(store, clock, name, method, {})
        if name == "discovery":
            board = console.route(store, clock, name, method, {})
            board.pop("draft_until", None)
            board.pop("rules_until", None)
            return dict(board, can_register=False, can_draft=False, next_at=None)
    if method == "POST" and name in (
        "decision",
        "edit",
        "inspection",
        "release/proposals",
        "release/revisions",
    ):
        return console.route(store, clock, name, method, api.request_body(event, 24_000))
    api.deny()


def route(run, subject, operator, method, path, query, event):
    store, clock, permit = session(run)
    from pjt03.operations.shared_io import isolated

    with isolated(store, clock, None):
        return _route(run, store, clock, permit, subject, operator, method, path, query, event)


def _route(run, store, clock, permit, subject, operator, method, path, query, event):
    flags = dict(
        manual_day=run.day.isoformat(),
        manual_now=clock.now().astimezone(JST).isoformat(),
        shared_daily=True,
        early=True,
        private_features=True,
    )
    if operator:
        result = _admin(store, clock, method, path, query, event, flags, server_clock=run.clock)
    elif method == "GET" and path == "/api/v1/session" and not query:
        result = dict(role="operator", **flags)
    elif path.startswith("/api/v1/") and not path.startswith("/api/v1/trial"):
        result = api.reader_route(
            Desk(store, clock, permit),
            run.clock,
            subject,
            "reader",
            method,
            path.removeprefix("/api/v1/"),
            query,
            event,
            count_metric=_count,
            receipt_limit=int(run.session_until.timestamp()),
        )
    else:
        api.deny()
    store.check()
    if operator and method == "GET" and path == "/api/admin/desk":
        if isinstance(run.base, Window):
            result["session_until"] = run.session_until.astimezone(JST).isoformat()
        # A row can expire while the rest of the dashboard is assembled.
        now = run.clock.now()
        result["articles"] = [
            item
            for item in result["articles"]
            if "owner_review_until" not in item
            or now < datetime.fromisoformat(item["owner_review_until"])
        ]
    return result
