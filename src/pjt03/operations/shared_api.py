"""Owner rehearsal of the daily desk and reader, using only the current run's ledger."""

from datetime import date

from pjt03.adapters.dynamo import Conflict
from pjt03.daily.desk import Desk
from pjt03.operations import api, console, manual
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
                store,
                clock,
                shared_start=date.fromisoformat(store.run.marker["first_day"]),
                server_clock=server_clock,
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


def route(base, clock, subject, operator, method, path, query, event):
    run = manual.current(base, clock, subject, stopped=True)
    if not operator and (method, path) == ("GET", "/api/v1/session") and not query:
        return _session(run)
    if not run or event.get("headers", {}).get("x-manual-run") != run.marker["run_id"]:
        raise api.ApiError(409, "RUN_CHANGED")
    store, clock, permit = session(run)
    from pjt03.operations.shared_io import isolated

    with isolated(store, clock, None):
        return _route(run, store, clock, permit, subject, operator, method, path, query, event)


def _session(run):
    """The one answer a stopped run still gives. It reads no article and no cost."""
    if run is None:
        return dict(role="operator", run_id=None)
    return dict(
        role="operator",
        run_id=run.marker["run_id"],
        paused="paused" in run.check(stopped=True),
        **_flags(run),
    )


def _flags(run):
    return dict(
        manual_day=run.marker["day"],
        manual_now=run.marker["manual_now"],
        shared_daily=True,
        early=True,
        private_features=True,
    )


def _route(run, store, clock, permit, subject, operator, method, path, query, event):
    if operator:
        result = _admin(
            store, clock, method, path, query, event, _flags(run), server_clock=run.clock
        )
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
        )
    else:
        api.deny()
    store.check()
    return result
