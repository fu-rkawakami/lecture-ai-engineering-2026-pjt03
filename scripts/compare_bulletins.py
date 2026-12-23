"""Matched development trials. No credentials, publication or persistent draft cache."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict

from pjt03.common.config import Hold
from pjt03.editorial.bulletin_policy import Treatment, format_for, targets
from pjt03.editorial.checks import read_article
from pjt03.editorial.claims import (
    JudgeHold,
    NumberMismatch,
    criteria,
    reference,
    sentences,
    verify_claims,
)
from pjt03.editorial.paper_pilot import article_selection, generate_selected, inputs


def judge_once(sel, draft, grant, edition, send, name, new):
    """Grade a frozen draft, with no opportunity to repair it or see the other verdict."""
    try:
        request = inputs(
            sel.event,
            "check",
            daily=True,
            early=True,
            edition=edition,
            treatment=Treatment(judge=True) if new else None,
            reference=reference(sel, draft, (grant,)),
            sentences=sentences(draft),
            criteria=criteria(sel, draft),
        )
        verify_claims(draft, sel, (grant,), send(name, request))
        return {"reason": "REVIEW_REQUIRED"}
    except (JudgeHold, NumberMismatch) as exc:
        return dict(reason=exc.reason, field=exc.detail["field"], sentence=exc.detail["sentence"])
    except Hold as exc:
        return dict(reason=exc.reason, invalid=True)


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


def compare_selected(sel, grant, banned, edition, send):
    """Run three independent drafts and reuse the third for the paired repair and judge."""
    if sel.event.routes != ("bulletin",) or not sel.included:
        raise Hold("PURPOSE_DENIED")
    cache = {}
    plans = {
        "base": None,
        "length": Treatment(adaptive=True),
        "basis": Treatment(adaptive=True, basis=True),
    }

    def run(name):
        return _trial(sel, grant, banned, edition, send, name, plans[name], cache)

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = dict(zip(plans, pool.map(run, plans), strict=True))
    basis, final = results["basis"]
    if basis["targeted"]:
        results["partial"] = _trial(
            sel,
            grant,
            banned,
            edition,
            send,
            "partial",
            Treatment(adaptive=True, basis=True, partial=True),
            cache,
        )
    else:
        results["partial"] = (dict(basis, reused=True), final)
    partial, final = results["partial"]
    stats = {name: metrics for name, (metrics, _) in results.items()}
    stats["format"] = format_for(sel.event.lead.facts)
    if final:
        draft = read_article(final)
        checked = article_selection(sel, draft)
        stats["judge"] = judge_once(checked, draft, grant, edition, send, "judge_check", True)
    return stats


def compare_revision(sel, draft, grant, banned, edition, send):
    """Compare rewrites on a synthetic draft. Never send its corrected version or label."""
    if sel.event.routes != ("bulletin",) or sel.event.lead.source.policy_id != "self-authored":
        raise Hold("PURPOSE_DENIED")
    cache = {}

    def provide(label, request):
        if label == "basis_article":
            return dict(
                basis=[dict(ref=i, quote=f) for i, f in enumerate(sel.event.lead.facts) if i],
                draft=asdict(draft),
            )
        return send(label, request)

    full, _ = _trial(
        sel, grant, banned, edition, provide, "basis", Treatment(adaptive=True, basis=True), cache
    )
    if not full["targeted"]:
        return {"basis": full}
    partial, _ = _trial(
        sel,
        grant,
        banned,
        edition,
        provide,
        "partial",
        Treatment(adaptive=True, basis=True, partial=True),
        cache,
    )
    return {"basis": full, "partial": partial}
