"""Protect scheduled work inside each existing daily limit, in integer micro-USD.

These counters live in TOTAL and share its revision and transaction. Never
assign older charges to a department by inference or release unresolved costs.
"""

import re
from datetime import date

from pjt03.adapters.dynamo import pack
from pjt03.common.config import Hold, OperationsLedger

PROVIDER_LIMITS = {"openai": 3_000_000, "google": 1_000_000}
DEVELOPMENT_PERCENT = 20
LIMIT_CHANGE = date(2026, 12, 26)
_TEMPORARY_LIMITS = {"openai": 3_500_000, "google": 0}
BUDGET_PURPOSES = frozenset({"daily", "manual", "dev"})
_PURPOSE_TO_POOL = {"daily": "daily", "manual": "manual", "dev": "development"}
_ALLOCATION_POOLS = frozenset(_PURPOSE_TO_POOL.values())


def validate_budget_purpose(purpose: object) -> str:
    """Require an explicit, trusted budget purpose. Never default to daily."""
    if type(purpose) is not str or purpose not in BUDGET_PURPOSES:
        raise Hold("PURPOSE_DENIED")
    return purpose


def row_budget_purpose(row: dict) -> str | None:
    """Read the persisted purpose of a reservation without re-inferring from keys."""
    if "budget_purpose" in row:
        purpose = row["budget_purpose"]
        if type(purpose) is not str or purpose not in BUDGET_PURPOSES:
            raise Hold("BUDGET_BLOCKED")
        return purpose
    if "development" in row:
        dev = row["development"]
        if type(dev) is not bool:
            raise Hold("BUDGET_BLOCKED")
        return "dev" if dev else "daily"
    return None


def has_legacy_daily_probe_day(store, cost_day: str) -> bool:
    """Detect a pre-#172 DAILY#PROBE_DAY#<day>/TOTAL row on the daily operations ledger."""
    if getattr(store, "settings", None) != OperationsLedger("daily"):
        return False
    response = store.client.get_item(
        TableName=store.table,
        Key=pack({"pk": "DAILY#PROBE_DAY#" + cost_day, "sk": "TOTAL"}),
        ConsistentRead=True,
    )
    return bool(response.get("Item"))


def settlement_total_pk(store, row: dict, *, simulated: bool = False) -> str:
    """Return the logical pk for the TOTAL row that holds `row`'s reservation.

    Pre-#172 daily-ledger reservations lack `budget_purpose` and were charged to
    `DAILY#PROBE_DAY#<cost_day>`, so settling them must never touch the shared
    `PROBE_DAY#<cost_day>` row.
    """
    if simulated:
        return "DAY#" + row["cost_day"]
    if (
        getattr(store, "settings", None) == OperationsLedger("daily")
        and "budget_purpose" not in row
    ):
        return "DAILY#PROBE_DAY#" + row["cost_day"]
    return "PROBE_DAY#" + row["cost_day"]


def limit_date(day: str | None) -> date | None:
    """Evaluate the caller-supplied JST cost day directly without rehearsal overrides."""
    if day is None:
        return None
    try:
        parsed = date.fromisoformat(day)
    except ValueError, TypeError:
        raise Hold("BUDGET_BLOCKED") from None
    if parsed.isoformat() != day:
        raise Hold("BUDGET_BLOCKED")
    return parsed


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


def _pool_line(pool, name):
    if not isinstance(pool, dict):
        raise Hold("BUDGET_BLOCKED")
    raw = pool.get(name)
    if raw is None:
        return _empty()
    if (
        not isinstance(raw, dict)
        or set(raw) != {"spent", "reserved"}
        or any(type(v) is not int or v < 0 for v in raw.values())
    ):
        raise Hold("BUDGET_BLOCKED")
    return raw


def breakdown(total, limit, *, day=None, manual=False):
    """Show actual shares and the most each kind of work can still reserve.

    Development (`dev`) always keeps the 20% share. Manual (`manual`) and daily
    (`daily`) draw from the shared daily/provider remaining room and never mix into
    `development` actuals.
    """
    limits = _base_limits(day)
    limit = effective_limit(limit, day=day)
    pools = total.get("allocation", {})
    if not isinstance(pools, dict) or not set(pools) <= _ALLOCATION_POOLS:
        raise Hold("BUDGET_BLOCKED")
    dev = pools.get("development", {})
    daily = pools.get("daily", {})
    manual_pool = pools.get("manual", {})
    for pool in (dev, daily, manual_pool):
        if not isinstance(pool, dict) or any(name not in limits for name in pool):
            raise Hold("BUDGET_BLOCKED")
    shared = total.get("providers", {})
    remaining = max(0, limit - total.get("spent_micro_usd", 0) - total.get("reserved_micro_usd", 0))
    dev_limit = limit * DEVELOPMENT_PERCENT // 100
    dev_lines = {name: _pool_line(dev, name) for name in limits}
    dev_room = max(0, dev_limit - sum(map(_used, dev_lines.values())))
    result = {}
    for name, base in limits.items():
        cap = provider_limit(total, name, day=day)
        provider = shared.get(name, _empty())
        test = dev_lines[name]
        regular = _pool_line(daily, name)
        manual_used = _pool_line(manual_pool, name)
        legacy = {k: provider[k] - test[k] - regular[k] - manual_used[k] for k in _empty()}
        if any(
            type(n) is not int or n < 0
            for values in (regular, manual_used, test, legacy)
            for n in values.values()
        ):
            raise Hold("BUDGET_BLOCKED")
        room = max(0, min(remaining, cap - _used(provider)))
        quota = min(dev_limit, base * DEVELOPMENT_PERCENT // 100 + (cap - base))
        # Old usage might all be testing: never let it unlock a second allowance.
        headroom = max(0, quota - _used(test) - _used(legacy))
        result[name] = dict(
            daily=regular,
            manual=manual_used,
            development=test,
            unallocated=legacy,
            daily_available=room,
            manual_available=room,
            development_limit=quota,
            development_available=min(room, dev_room, headroom),
        )
    unclassified = sum(_used(line["unallocated"]) for line in result.values())
    for line in result.values():
        line["development_available"] = min(
            line["development_available"], max(0, dev_room - unclassified)
        )
    return result


def _bucket(total, name, pool):
    return total.setdefault("allocation", {}).setdefault(pool, {}).setdefault(name, _empty())


def reserve_share(total, name, amount, *, purpose: str, day=None, verified_manual: bool = False):
    purpose = validate_budget_purpose(purpose)
    if purpose == "manual" and not verified_manual:
        raise Hold("PURPOSE_DENIED")
    shares = breakdown(total, total["limit_micro_usd"], day=day)
    if purpose == "dev":
        if amount > shares[name]["development_available"]:
            raise Hold("BUDGET_BLOCKED")
    elif purpose == "manual":
        if amount > shares[name]["manual_available"]:
            raise Hold("BUDGET_BLOCKED")
    elif amount > shares[name]["daily_available"]:
        raise Hold("BUDGET_BLOCKED")
    _bucket(total, name, _PURPOSE_TO_POOL[purpose])["reserved"] += amount


def extend_share(total, name, extra, *, row=None, purpose: str | None = None):
    resolved = row_budget_purpose(row) if row is not None else validate_budget_purpose(purpose)
    if resolved is None:
        return  # legacy unallocated reservation
    _bucket(total, name, _PURPOSE_TO_POOL[resolved])["reserved"] += extra


def settle_share(total, row, name, actual):
    purpose = row_budget_purpose(row)
    if purpose is None:
        return  # legacy unallocated reservation
    line = _bucket(total, name, _PURPOSE_TO_POOL[purpose])
    if line["reserved"] < row["reserved_micro_usd"]:
        raise Hold("BUDGET_BLOCKED")
    line["reserved"] -= row["reserved_micro_usd"]
    line["spent"] += actual
