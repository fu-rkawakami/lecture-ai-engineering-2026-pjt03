"""Daily budget ceiling helpers and status classification for the admin dashboard."""

from typing import Literal

from pjt03.common.config import Hold
from pjt03.run_control.allocations import (
    LIMIT_CHANGE,
    breakdown,
    effective_limit,
    limit_date,
    provider_limit,
    supplement,
)
from pjt03.run_control.costs import PROVIDER_LIMITS

BudgetStatus = Literal["OK", "AT_LIMIT", "EXCEEDED", "UNKNOWN"]


def _nonneg_int(value: object) -> bool:
    return type(value) is int and value >= 0


def provider_ceilings(
    limit: int, row: dict | None = None, *, day: str | None = None
) -> dict[str, int]:
    """Effective daily per-provider ceilings in integer micro-USD."""
    current = row or {}
    ceilings = {}
    for name in PROVIDER_LIMITS:
        cap = provider_limit(current, name, day=day)
        if name == "google" and cap:
            cap += supplement(current)[0]
        ceilings[name] = min(limit, cap)
    return ceilings


def daily_budget_status(
    limit: object,
    total: object,
    *,
    day: str | None = None,
    legacy_conflict: bool = False,
) -> BudgetStatus | None:
    """Classify today's real PROBE_DAY TOTAL ledger against applicable caps."""
    if limit is None or (type(limit) is int and limit == 0):
        return None
    if type(limit) is not int or limit < 0:
        return "UNKNOWN"
    if legacy_conflict:
        return "UNKNOWN"
    if total is None:
        total = {}
    if not isinstance(total, dict):
        return "UNKNOWN"
    try:
        ceilings = provider_ceilings(limit, total, day=day)
        overall = effective_limit(limit, day=day)
        cutover = limit_date(day) == LIMIT_CHANGE
    except Hold, KeyError, TypeError, AttributeError:
        return "UNKNOWN"
    if any(type(cap) is not int or cap < 0 for cap in ceilings.values()):
        return "UNKNOWN"
    if not total:
        return "OK"
    if day is not None:
        if "pk" in total and total["pk"] != "PROBE_DAY#" + day:
            return "UNKNOWN"
        if "sk" in total and total["sk"] != "TOTAL":
            return "UNKNOWN"
    if "limit_micro_usd" in total and (
        type(total["limit_micro_usd"]) is not int or total["limit_micro_usd"] != limit
    ):
        return "UNKNOWN"
    spent = total.get("spent_micro_usd")
    reserved = total.get("reserved_micro_usd")
    if not (_nonneg_int(spent) and _nonneg_int(reserved)):
        return "UNKNOWN"
    raw_providers = total.get("providers", {})
    if not isinstance(raw_providers, dict):
        return "UNKNOWN"
    if any(name not in ceilings for name in raw_providers):
        return "UNKNOWN"
    provider_amounts: dict[str, tuple[int, int]] = {}
    for name in ceilings:
        if name not in raw_providers:
            provider_amounts[name] = (0, 0)
            continue
        entry = raw_providers[name]
        if not isinstance(entry, dict):
            return "UNKNOWN"
        p_spent = entry.get("spent")
        p_reserved = entry.get("reserved")
        if not (_nonneg_int(p_spent) and _nonneg_int(p_reserved)):
            return "UNKNOWN"
        provider_amounts[name] = (p_spent, p_reserved)
    attributed_spent = sum(p_spent for p_spent, _ in provider_amounts.values())
    attributed_reserved = sum(p_reserved for _, p_reserved in provider_amounts.values())
    if spent != attributed_spent or reserved != attributed_reserved:
        return "UNKNOWN"
    if "allocation" in total:
        if not isinstance(total["allocation"], dict):
            return "UNKNOWN"
        try:
            breakdown(total, limit, day=day)
        except Hold, KeyError, TypeError, AttributeError:
            return "UNKNOWN"
    checks = [
        (spent, reserved, overall),
        *(
            (provider_amounts[name][0], provider_amounts[name][1], cap)
            for name, cap in ceilings.items()
            # The switch day's prior charges still count towards the combined cap.
            if cap or (not cutover and provider_amounts[name] != (0, 0))
        ),
    ]
    if any(settled > cap for settled, _, cap in checks):
        return "EXCEEDED"
    if any(settled + held >= cap for settled, held, cap in checks):
        return "AT_LIMIT"
    return "OK"
