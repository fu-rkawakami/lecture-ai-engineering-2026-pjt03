"""Test helper: one matched development trial arm. Moved verbatim from the retired compare script."""

from pjt03.common.config import Hold
from pjt03.editorial.bulletin_policy import targets
from pjt03.editorial.paper_pilot import generate_selected, inputs


def _trial(
    sel, grant, banned, edition, send, name, policy, cache, *, on_check=None, detail_premises=False
):
    row = {"status": "HELD", "reason": "UNAVAILABLE"}
    affected = ()
    previous = None
    measured = {}

    def invoke(event, stage, repair_phase, **fields):
        nonlocal affected, previous
        request = inputs(event, stage, daily=True, early=True, edition=edition, **fields)
        if repair_phase == "initial" and name == "partial":
            old, reply = cache[stage]
            if old != request:
                raise Hold("UNMATCHED_INITIAL")
            return reply
        if stage == "article" and repair_phase == "repair":
            repair = fields["repair_request"]
            affected = targets(repair)
            previous = repair["previous"]
        if stage == "check":
            if on_check is not None:
                on_check(repair_phase, fields["sentences"])
            measured[repair_phase + "_chars"] = sum(
                len(s["text"]) for s in fields["sentences"] if s["field"] != "title"
            )
        label = name + "_" + ("repair_" if repair_phase == "repair" else "") + stage
        reply = send(label, request)
        if name == "basis" and repair_phase == "initial":
            cache[stage] = (request, reply)
        return reply

    generate_selected(
        sel,
        row,
        grant,
        invoke,
        banned,
        auto_repair=True,
        with_question=False,
        product_review=True,
        treatment=policy,
        detail_premises=detail_premises,
    )
    final = row.get("article") or row.get("held_article")
    if on_check is not None:
        measured["revised"] = previous is not None
    measured["final"] = row["reason"]
    measured["initial"] = row.get("auto_repair", row)["reason"]
    measured["targeted"] = bool(affected)
    if previous is not None and final and affected:
        measured["outside_edits"] = sum(
            previous.get(k) != final.get(k)
            for k in (previous.keys() | final.keys()) - set(affected)
        )
    return measured, final
