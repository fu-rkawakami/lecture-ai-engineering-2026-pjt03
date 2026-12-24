"""Deterministic one-per-issue trial. No HTTP, database, publication or wall clock here."""

from datetime import date

from pjt03.common.config import Hold
from pjt03.discovery import bulletins
from pjt03.editorial.bulletin_policy import Treatment
from pjt03.editorial.paper_pilot import (
    LECTURES,
    TOPICS,
    checked_selection,
    generate_selected,
    inputs,
)
from pjt03.evaluation import require


def choose(additions, allowed):
    """Keep the source rotation. Never borrow from a different day or send a second pick."""
    chosen = []
    seen = set()
    for day, rows in sorted(additions.items()):
        require(date(2026, 12, 2) <= date.fromisoformat(day) <= date(2026, 12, 24))
        for name, row in rows:
            key = bulletins.identity(row)
            if key in seen or not row["eligible"]:
                continue
            seen.add(key)
            if allowed(name, row):
                chosen.append(dict(issue=day, name=name, row=row))
                break
    return chosen


def evaluate(event, grant, banned, send, edition):
    """Use the same edition's prompts in all historical slots. Return verified text only."""
    require(event.routes == ("bulletin",))

    def invoke(ev, stage, repair_phase="initial", **fields):
        prompt, wire = inputs(ev, stage, daily=True, early=True, edition=edition, **fields)
        return send(stage, repair_phase, prompt, wire)

    try:
        selection = checked_selection(
            event, invoke(event, "select", lectures=LECTURES, topics=TOPICS)
        )
    except Hold as exc:
        return exc.reason, None
    if not selection.included:
        return "EXCLUDED", None
    result = {}
    generate_selected(
        selection,
        result,
        grant,
        invoke,
        banned,
        auto_repair=True,
        product_review=True,
        with_question=False,
        treatment=Treatment(adaptive=True, basis=True),
    )
    if result.get("status") != "DRAFT":
        return result.get("reason", "NO_DRAFT"), None
    return "REVIEW_REQUIRED", {field: result[field] for field in ("article", "selection", "proof")}
