"""Offline supply scenarios. Input contains only issue dates and aggregate counts."""

from datetime import date, timedelta


def _count(value):
    if type(value) is not int or value < 0:
        raise ValueError("expected a nonnegative integer")
    return value


def compare(days, *, mixed=False, include_paper_reserve=False, reserve=1, floor=1, cap=5):
    """Reserve up to N fresh arrivals without seeing tomorrow's supply.

    An arrival from yesterday can be used today only. Only explicitly counted
    fresh papers enter the optional mixed counterfactual. Missing history breaks a series.
    The cap applies to simulated slots, not to the independent input counts.
    """
    if _count(reserve) > _count(cap) or not 1 <= _count(floor) <= cap:
        raise ValueError("invalid policy")
    if include_paper_reserve and not mixed:
        raise ValueError("paper reserve requires paper observations")
    rows = []
    prev = None
    for key, day in sorted(days.items()):
        issue = date.fromisoformat(key)
        if key != issue.isoformat() or (prev and issue != prev + timedelta(days=1)):
            raise ValueError("supply window must be consecutive")
        prev = issue
        products = _count(day["products"])
        movable = _count(day["carryable"])
        if movable > products or products > _count(day["tested"]):
            raise ValueError("inconsistent counts")
        if mixed and day["papers"] is None:
            continue
        total = products + (_count(day["papers"]) if mixed else 0)
        if include_paper_reserve:
            papers = _count(day["paper_carryable"])
            if papers > day["papers"]:
                raise ValueError("inconsistent paper counts")
            movable += papers
        rows.append(
            dict(
                issue=key,
                products=products,
                papers=day["papers"],
                tested=day["tested"],
                fresh=total,
                movable=movable,
                base=min(cap, total),
            )
        )
    incoming = 0
    for i, row in enumerate(rows):
        consecutive = i + 1 < len(rows) and date.fromisoformat(
            rows[i + 1]["issue"]
        ) == date.fromisoformat(row["issue"]) + timedelta(days=1)
        available = row["fresh"] + incoming
        saved = min(reserve, row["movable"], max(0, available - floor)) if consecutive else 0
        row.update(
            incoming=incoming,
            saved=saved,
            filled=min(cap, available - saved),
            overflow=max(0, available - saved - cap),
        )
        incoming = saved
    return rows


def gap_matches(rows, issues):
    """Match observed links to gap dates. Missing feed history is never a zero."""
    for day, n in issues.items():
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError("expected ISO issue date")
        _count(n)
    matches = {}
    for row in rows:
        key = row["issue"]
        if not _count(row["base"]) and issues.get(key):
            matches[key] = dict(links=issues[key], tested=row["tested"] > 0)
    return matches
