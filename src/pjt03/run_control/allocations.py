"""Protect scheduled work inside each existing daily limit, in integer micro-USD.

These counters live in TOTAL and share its revision and transaction. Never
assign older charges to a department by inference or release unresolved costs.
"""

import re
from datetime import date

from pjt03.common.config import Hold
from pjt03.common.rehearsal import rehearsal, review_date

PROVIDER_LIMITS = {"openai": 3_000_000, "google": 1_000_000}
DEVELOPMENT_PERCENT = 20
LIMIT_CHANGE = date(2026, 12, 26)
_TEMPORARY_LIMITS = {"openai": 3_500_000, "google": 0}


def limit_date(day: str | None) -> date | None:
    """JST reservation day. A frozen editorial clock must not extend a spending policy."""
    if day is None:
        return None
    try:
        parsed = date.fromisoformat(day)
    except ValueError, TypeError:
        raise Hold("BUDGET_BLOCKED") from None
    if parsed.isoformat() != day:
        raise Hold("BUDGET_BLOCKED")
    return review_date(parsed)


def temporary_limits(day: str | None) -> bool:
    today = limit_date(day)
    return today is not None and LIMIT_CHANGE <= today < date(2027, 1, 15)


def effective_limit(limit, *, day):
    # The signed grant and historical TOTAL keep their original, possibly lower, limits.
    return min(limit, sum(_TEMPORARY_LIMITS.values())) if temporary_limits(day) else limit


def _base_limits(day):
    return _TEMPORARY_LIMITS if temporary_limits(day) else PROVIDER_LIMITS


def google_extra(total):
    """Only an operator-approved entry on the matching cost day can raise the cap."""
    grant = total.get("google_dev_grant")
    if grant is None:
        return 0
    if not isinstance(grant, dict):
        raise Hold("BUDGET_BLOCKED")
    day, amount = grant.get("day"), grant.get("extra_micro_usd")
    if not (
        type(day) is str
        and day
        and total.get("pk") == "PROBE_DAY#" + day
        and total.get("sk") == "TOTAL"
        and type(amount) is int
        and 0 < amount <= 250_000
    ):
        raise Hold("BUDGET_BLOCKED")
    return amount


def supplement(total):
    """Owner grant limited to five enumerated events in one December issue."""
    data = total.get("google_replay_grant")
    if data is None:
        return 0, ()
    if not isinstance(data, dict):
        raise Hold("BUDGET_BLOCKED")
    amount = data.get("extra_micro_usd")
    events = data.get("events")
    if not (
        total.get("pk") == "PROBE_DAY#2026-12-22"
        and total.get("sk") == "TOTAL"
        and data.get("day") == "2026-12-22"
        and data.get("edition") == "2026-12-23"
        and type(amount) is int
        and 0 < amount <= 750_000
        and isinstance(events, list)
        and 1 <= len(events) <= 5
        and all(isinstance(e, str) and re.fullmatch("[a-f0-9]{64}", e) for e in events)
        and len(set(events)) == len(events)
    ):
        raise Hold("BUDGET_BLOCKED")
    return amount, events


def provider_limit(total, provider, *, day=None):
    base = _base_limits(day).get(provider, 0)
    return base + (google_extra(total) if provider == "google" and base else 0)


def _empty():
    return {"spent": 0, "reserved": 0}


def _used(line):
    return line["spent"] + line["reserved"]


def _development_percent(day):
    """One JST day in the owner's live window. Never use the simulated article date."""
    io = rehearsal.get()
    if io is not None and day == "2026-12-27" and limit_date(day) == date(2026, 12, 27):
        from pjt03.operations.owner_window import window

        if window(io.store):
            return 40
    return DEVELOPMENT_PERCENT


def breakdown(total, limit, *, day=None):
    """Show actual shares and the most each kind of work can still reserve."""
    limits = _base_limits(day)
    limit = effective_limit(limit, day=day)
    pools = total.get("allocation", {})
    dev = pools.get("development", {})
    daily = pools.get("daily", {})
    shared = total.get("providers", {})
    remaining = max(0, limit - total.get("spent_micro_usd", 0) - total.get("reserved_micro_usd", 0))
    percent = _development_percent(day)
    dev_limit = limit * percent // 100
    dev_room = max(0, dev_limit - sum(map(_used, dev.values())))
    result = {}
    for name, base in limits.items():
        cap = provider_limit(total, name, day=day)
        provider = shared.get(name, _empty())
        test = dev.get(name, _empty())
        regular = daily.get(name, _empty())
        legacy = {k: provider[k] - test[k] - regular[k] for k in _empty()}
        if any(
            type(n) is not int or n < 0
            for values in (regular, test, legacy)
            for n in values.values()
        ):
            raise Hold("BUDGET_BLOCKED")
        room = max(0, min(remaining, cap - _used(provider)))
        quota = min(dev_limit, base * percent // 100 + (cap - base))
        # Old usage might all be testing: never let it unlock a second allowance.
        headroom = max(0, quota - _used(test) - _used(legacy))
        result[name] = dict(
            daily=regular,
            development=test,
            unallocated=legacy,
            daily_available=room,
            development_limit=quota,
            development_available=min(room, dev_room, headroom),
        )
    unclassified = sum(_used(line["unallocated"]) for line in result.values())
    for line in result.values():
        line["development_available"] = min(
            line["development_available"], max(0, dev_room - unclassified)
        )
    return result


def _bucket(total, name, purpose):
    return total.setdefault("allocation", {}).setdefault(purpose, {}).setdefault(name, _empty())


def reserve_share(total, name, amount, *, development, day=None):
    if (
        development
        and amount
        > breakdown(total, total["limit_micro_usd"], day=day)[name]["development_available"]
    ):
        raise Hold("BUDGET_BLOCKED")
    _bucket(total, name, "development" if development else "daily")["reserved"] += amount


def extend_share(total, name, extra, *, development=True):
    _bucket(total, name, "development" if development else "daily")["reserved"] += extra


def settle_share(total, row, name, actual):
    if "development" not in row:
        return  # legacy reservation
    line = _bucket(total, name, "development" if row["development"] else "daily")
    if line["reserved"] < row["reserved_micro_usd"]:
        raise Hold("BUDGET_BLOCKED")
    line["reserved"] -= row["reserved_micro_usd"]
    line["spent"] += actual
