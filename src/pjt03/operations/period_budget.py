"""Real-day attestations and one-use reservation checks for the new owner period."""

from dataclasses import dataclass
from datetime import date

from pjt03.adapters.dynamo import Store
from pjt03.common.clock import JST, millis
from pjt03.common.config import Hold
from pjt03.common.rehearsal import rehearsal
from pjt03.operations import owner_period as period
from pjt03.operations.owner_period import fingerprint, require
from pjt03.run_control.allocations import breakdown


def today(store):
    return str(store.run.clock.now().astimezone(JST).date())


def _image(row):
    return [row["revision"], fingerprint(row)]


def _remember(watch, row):
    watch.setdefault(row["pk"], {})[row["sk"]] = _image(row)


def stamp_settlement(rows):
    """Seal the changed rows on the attempt itself. Do not read or write the safety row."""
    for attempt in rows:
        if (
            attempt["pk"].startswith("PROBE#")
            and attempt["sk"].startswith("TRY#")
            and attempt.get("status") == "SETTLED"
            and "period" in attempt
        ):
            updates = {}
            for row in rows:
                if row is not attempt and row["pk"].startswith("PROBE"):
                    _remember(updates, dict(row, revision=row.get("revision", 0) + 1))
            attempt["closed"] = updates
            attempt["closure"] = fingerprint(dict(attempt, revision=attempt["revision"] + 1))


def _ledger(store, state, *, ticket=None, initial=False):
    # The reservation saves exact versions, not a prediction of a later charge.
    # Accept its settlement once, then carry the new versions into the next CAS.
    watch = state["watch"]
    if "tail" in state:
        pk, sk = state["tail"]
        attempt = Store.get(store, pk, sk)
        if ticket is not None:
            require((ticket.pk, ticket.sk) == (pk, sk) and attempt.get("status") == "RESERVED")
        else:
            require(
                attempt.get("status") == "SETTLED"
                and attempt.get("period") == state["period"]
                and attempt["revision"] == watch[pk][sk][0] + 1
                and attempt.get("closure")
                == fingerprint({k: v for k, v in attempt.items() if k != "closure"})
            )
            for partition, updates in attempt["closed"].items():
                watch.setdefault(partition, {}).update(updates)
            _remember(watch, attempt)
            del state["tail"]
    else:
        require(ticket is None)
    day = today(store)
    current = "PROBE_DAY#" + day
    for pk in set(watch) | {"PROBE_STOP", "PROBE_PENDING", current}:
        actual = {}
        for row in Store.query(store, pk, ""):
            require(
                row.get("expires_at") == store.expires
                and type(row.get("revision")) is int
                and row["revision"] > 0
            )
            if pk == "PROBE_STOP":
                require(not row.get("stopped"))
            if ticket is None:
                require(not row.get("active") and row.get("status") not in ("RESERVED", "UNKNOWN"))
                if pk.startswith("PROBE_DAY#"):
                    require(not row.get("reserved_micro_usd", 0))
            actual[row["sk"]] = _image(row)
        if initial and pk not in watch:
            watch[pk] = actual
        else:
            require(actual == watch.get(pk, {}))
    return watch


def confirm_costs(
    run,
    *,
    cost_day,
    stops_clear,
    pending_clear,
    costs_verified,
    other_spent,
    other_pending,
    other_limit,
    other_routes,
):
    """Independent physical-day check including deleted spend, pending and enforced future use.

    other_limit is an all-in cap through JST midnight. No inferred zero or daily reset
    from moving the editorial clock. An unresolved local attempt always blocks.
    """
    store, clock, _ = period.shared_run.session(run)
    state = period.state_for(store)
    period.record(store, state, "START")
    require(
        cost_day == today(store)
        and all(x is True for x in (stops_clear, pending_clear, costs_verified))
        and all(type(v) is int and v >= 0 for v in (other_spent, other_pending, other_limit))
        and other_routes in ("stopped", "enforced")
        and other_limit >= other_spent + other_pending
    )
    store.check_openai_stops(clock.now())
    _ledger(store, state, initial=True)
    require(cost_day == today(store))
    period._attest(
        store,
        state,
        "COST#" + cost_day,
        day=cost_day,
        other_limit=other_limit,
        other_spent=other_spent,
        other_pending=other_pending,
        other_routes=other_routes,
        stops_clear=True,
        pending_clear=True,
        costs_verified=True,
    )


@dataclass
class Order:
    day: date
    event: object
    stage: str
    request_hash: str
    route: object
    ticket: object = None
    sent: bool = False


def active(io):
    store = io.store
    state = period.state_for(store)
    started = period.record(store, state, "START")
    # Let the existing unsent rollover path release the previous day's reservation.
    cost_day = (
        io.order.ticket._fresh_token.cost_day if io.order and io.order.ticket else today(store)
    )
    grant = period.record(store, state, "COST#" + cost_day)
    events = period.approved(store, io.clock, state)
    window, day = period._window(store, io.clock)
    require(
        io.inputs is not None
        and io.inputs.send is not None
        and not io.inputs.feeds
        and not io.inputs.documents
    )
    snapshot = store.get(period.INBOX, "RUN#" + window.day)
    require(
        day >= started["first"]
        and millis(io.inputs.as_of) == snapshot["as_of"]
        and millis(io.send_deadline()) <= snapshot["send_until"]
        and io.retention_deadline().timestamp() <= snapshot["until"]
    )
    return state, grant, events, day


def check(io, *, sending=False):
    order = io.order
    require(order is not None and not order.sent)
    state, grant, events, day = active(io)
    from pjt03.run_control.costs import editorial_route

    require(
        io is rehearsal.get()
        and order.stage in ("select", "article", "check", "question")
        and order.route == editorial_route(order.stage)
    )
    require(day == str(order.day) and order.event in events)
    ticket = order.ticket
    _ledger(io.store, state, ticket=ticket)
    if ticket:
        attempt = io.store.get(ticket.pk, ticket.sk)
        require(
            attempt["request_hash"] == order.request_hash
            and attempt["stage"] == order.stage
            and attempt["event_id"] == order.event.event_id
        )
        if sending:
            require(attempt["cost_day"] == today(io.store) and ticket._fresh_token.used)
    else:
        require(not sending)
    return state, grant


def check_cache(store, cached, request_hash):
    io = rehearsal.get()
    require(io and io.store is store and io.order and io.order.request_hash == request_hash)
    state, _ = check(io)
    order = io.order
    key = fingerprint([order.event.event_id, order.stage, None])
    pk = "PROBE#" + str(order.day)
    require("RUN#" + key in state["watch"].get(pk, {}))
    prior = store.get(pk, "RUN#" + key)
    attempt = store.get(pk, f"TRY#{key}#{prior.get('attempt_no')}")
    require(
        prior.get("status") == "SETTLED"
        and prior.get("request_hash") == request_hash
        and attempt.get("period") == state["period"]
        and attempt.get("outcome") == "DONE"
        and attempt.get("output_hash") == cached.get("hash")
    )


def before_reserve(store, day, event_id, stage, request_hash, route, phase, versions, simulated):
    io = rehearsal.get()
    require(
        io
        and io.store is store
        and io.order
        and io.order.ticket is None
        and not simulated
        and (day, event_id, stage, request_hash, route)
        == (
            io.order.day,
            io.order.event.event_id,
            io.order.stage,
            io.order.request_hash,
            io.order.route,
        )
        and phase in (None, "initial")
        and all(v is None for v in versions)
    )
    io.check_send()


def reserve(io, ticket, rows):
    store = io.store
    state, grant = check(io)
    run, attempt, total, pending = rows[:4]
    pk = ticket.pk
    require(
        attempt["cost_day"] == grant["day"] == today(store)
        and total["limit_micro_usd"] == store.run.permit.limit
        and attempt["development"] is True
        and attempt["route"]["provider"] == "openai"
    )
    # The normal reservation has already deducted this request. The remaining
    # share is the minimum of total, provider and development headroom.
    if (
        breakdown(total, total["limit_micro_usd"], day=grant["day"])["openai"][
            "development_available"
        ]
        < grant["other_limit"]
    ):
        raise Hold("BUDGET_BLOCKED")
    watch = state["watch"]
    if pk not in watch:
        require(not any(Store.query(store, pk, "")))
    if ticket.number > 1:
        require(run["sk"] in watch.get(pk, {}))
        previous = store.get(pk, f"TRY#{ticket.key}#{ticket.number - 1}")
        require(
            previous.get("period") == state["period"]
            and previous.get("actual_micro_usd") == 0
            and (
                previous.get("outcome") == "TEMPORARY_FAILURE"
                or (previous.get("outcome") == "CANCELLED" and previous.get("rollover_cancel_sk"))
            )
        )
    attempt["period"] = state["period"]
    state["tail"] = [pk, ticket.sk]
    for row in rows:
        _remember(watch, dict(row, expires_at=store.expires, revision=row.get("revision", 0) + 1))
    end = io.send_deadline()
    now = store.run.clock.now().astimezone(JST)
    if str(now.date()) != grant["day"] or now + period.shared_io.SEND_MARGIN >= end:
        raise Hold("PERMISSION_CHANGED")
    period._save(store, state, *rows)
    io.order.ticket = ticket
