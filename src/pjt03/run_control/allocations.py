"""Protect scheduled work inside each existing daily limit, in integer micro-USD.

These counters live in TOTAL and share its revision and transaction. Never
assign older charges to a department by inference or release unresolved costs.
"""

from pjt03.common.config import Hold

PROVIDER_LIMITS = {"openai": 3_000_000, "google": 1_000_000}
DEVELOPMENT_PERCENT = 20


def _empty():
    return {"spent": 0, "reserved": 0}


def _used(line):
    return line["spent"] + line["reserved"]


def breakdown(total, limit):
    """Show actual shares and the most each kind of work can still reserve."""
    pools = total.get("allocation", {})
    dev = pools.get("development", {})
    daily = pools.get("daily", {})
    shared = total.get("providers", {})
    remaining = max(0, limit - total.get("spent_micro_usd", 0) - total.get("reserved_micro_usd", 0))
    dev_limit = limit * DEVELOPMENT_PERCENT // 100
    dev_room = max(0, dev_limit - sum(map(_used, dev.values())))
    result = {}
    for name, cap in PROVIDER_LIMITS.items():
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
        quota = min(dev_limit, cap * DEVELOPMENT_PERCENT // 100)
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


def reserve_share(total, name, amount, *, development):
    if (
        development
        and amount > breakdown(total, total["limit_micro_usd"])[name]["development_available"]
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
