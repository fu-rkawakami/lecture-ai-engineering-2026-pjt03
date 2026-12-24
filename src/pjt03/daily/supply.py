"""Count initial, automatic arrivals independently of moderation and later recovery."""

from collections import Counter
from datetime import timedelta

from . import pipeline

KINDS = ("papers", "products", "assisted")


def origin(release):
    if release is None:
        return "papers"
    rights = release["rights"]
    if not rights.get("replay_id") and (
        rights.get("rule_id") or rights.get("record_grant") or rights.get("bulletin_key")
    ):
        return "products"
    return "assisted"


def freeze(arrivals):
    # Older checkpoints and noninitial supplements are never inferred to be automatic.
    counts = Counter(arrivals.values())
    if counts.keys() - set(KINDS):
        return None
    return {key: counts[key] for key in KINDS}


def measured(night):
    stages = pipeline.measured(night)
    if stages is None:
        return None
    if "initial_supply" not in night and not stages["passed"]:
        return freeze({})
    saved = night.get("initial_supply")
    if not isinstance(saved, dict) or set(saved) != set(KINDS):
        return None
    if any(type(x) is not int or x < 0 for x in saved.values()):
        return None
    if sum(saved.values()) != stages["passed"]:
        return None
    return dict(saved)


def report(start, end, nights):
    """Inclusive calendar range. A missing day prevents a pass, even at a high mean."""
    length = (end - start).days + 1
    if length < 2:
        raise ValueError("multiple dates required")
    days = {}
    for offset in range(length):
        day = (start + timedelta(days=offset)).isoformat()
        days[day] = measured(nights.get(day, {}))
    known = [v for v in days.values() if v is not None]
    products = sum(v["products"] for v in known)
    total = products + sum(v["papers"] for v in known)
    complete = len(known) == length
    # Keep the original mean for historical comparisons. A large day cannot
    # make up for several empty days in the seven-day operational test.
    fulfilled = sum(v["products"] >= 3 and v["papers"] + v["products"] >= 5 for v in known)
    return dict(
        days=days,
        measured_days=len(known),
        automatic=total,
        products=products,
        mean=total / length if complete else None,
        product_mean=products / length if complete else None,
        five_with_three_days=fulfilled,
        week_met=(fulfilled >= 6) if complete and length == 7 else None,
        zero_days=sum(not (v["papers"] or v["products"]) for v in known),
        target_met=(total >= 3 * length and products >= 2 * length) if complete else None,
    )
