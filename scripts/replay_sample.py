"""Deterministic product trials with and without one-per-issue sampling. No HTTP, database, publication or wall clock here."""

from datetime import date

from pjt03.common.config import Hold, digest, encoded
from pjt03.discovery import bulletins
from pjt03.editorial.bulletin_policy import Treatment
from pjt03.editorial.paper_pilot import (
    LECTURES,
    TOPICS,
    checked_selection,
    generate_selected,
    inputs,
    priority,
)
from pjt03.evaluation import require


def choose(additions, allowed, *, one_per_issue=True):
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
                if one_per_issue:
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


def remaining(additions, allowed, previous):
    """Keep the original issue and source order. A past attempt counts even if it failed."""
    cases = choose(additions, allowed, one_per_issue=False)
    available = {bulletins.identity(x["row"]): x["issue"] for x in cases}
    require(all(available.get(key) == issue for key, issue in previous.items()))
    return [x for x in cases if bulletins.identity(x["row"]) not in previous]


def selection_trial(event, send, edition, release):
    """Score before drafting. Checkpoint only validated decisions for this run until drafting."""
    require(event.routes == ("bulletin",))
    prompt, wire = inputs(
        event, "select", daily=True, early=True, edition=edition, lectures=LECTURES, topics=TOPICS
    )
    output = send("select", "initial", prompt, wire)
    selection = checked_selection(event, output)
    if not selection.included:
        return None
    return priority(selection, release), output


def checkpoint(slot, decision):
    """Include this in the atomic selection commit. Keep the payload off the client."""
    return dict(slot, decision=digest(encoded(decision)), pending=decision)


def recover_selection(slot, ticket, *, partition, grant, now, issue, event, pin):
    """Recover only a settled, unused selection in the same frozen trial."""
    require(slot["state"] == slot["result"] == "SELECTED" and not slot["reserved"])
    require(ticket["state"] == "SETTLED" and not ticket["reserved"])
    for row in (slot, ticket):
        require(row["pk"] == partition and row["grant"] == grant and now < row["expires_at"])
    require(slot["sk"].startswith("ITEM#") and slot["sk"][5:].isdigit())
    require(ticket["sk"] == f"TRY#{int(slot['sk'][5:])}#initial_select")
    require(slot["issue"] == issue and slot["event"] == event and slot["pin"] == pin)
    require(slot["steps"] == {"initial_select": ticket["usage"]})
    require(slot["spent"] == ticket["usage"]["micros"])
    decision = slot.get("pending")
    require(isinstance(decision, dict) and slot["decision"] == digest(encoded(decision)))
    return decision


def draft_trial(event, output, grant, banned, send, edition, release):
    """Manual replay with separate summary and detail. No quiz or release."""
    from pjt03.editorial.bulletin_policy import article_output

    require(event.routes == ("bulletin",))
    selection = checked_selection(event, output)
    priority(selection, release)
    treatment = Treatment(adaptive=True, basis=True, split_detail=True)

    def invoke(ev, stage, repair_phase="initial", **fields):
        require(stage in ("article", "check"))
        if stage == "article":
            fields["treatment"] = treatment
        prompt, wire = inputs(ev, stage, daily=True, early=True, edition=edition, **fields)
        result = send(stage, repair_phase, prompt, wire)
        if stage == "article":
            return article_output(result, treatment, ev, fields.get("repair_request"))
        return result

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
        allow_brief=True,
        detail_premises=True,
    )
    if result.get("status") != "DRAFT":
        return result.get("reason", "NO_DRAFT"), None
    return "REVIEW_REQUIRED", {k: result[k] for k in ("article", "selection", "proof")}
