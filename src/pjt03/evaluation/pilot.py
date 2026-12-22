"""Offline diagnostics for the development pilot, separate from final evaluation."""

from collections import Counter
from dataclasses import asdict, replace

from pjt03.common.config import digest, encoded
from pjt03.editorial.claims import NumberMismatch, reference, verify_claims
from pjt03.editorial.flags import review_flags
from pjt03.editorial.paper_pilot import LIMITS
from pjt03.editorial.saved_papers import check_draft, checked_rows
from pjt03.editorial.selection import select
from pjt03.evaluation import integer, require
from pjt03.run_control.costs import NEON, ROUTES, Usage


def _accounting(pairs, report, first):
    """Recalculate cost from archived tokens. Never count the carried reservation twice."""
    events = {e.lead.version for e, _ in pairs}
    seen = set()
    settled, pending = Counter(), Counter()
    steps = Counter()
    calls = report["calls"]
    carried = integer(report.get("carried_micro_usd", 0))
    require(bool(carried) == (first is not None))
    if first is not None:
        require(first["result"] == "STOPPED" and len(first["calls"]) == 1)
        for key in ("purpose", "policy", "manifest", "topic_hash", "max_micro_usd"):
            require(first["policy"][key] == report["policy"][key])
        previous = first["calls"][0]
        require(previous["id"] == pairs[0][0].lead.version and previous["stage"] == "select")
        require(previous["actual_micro_usd"] is None and previous["reason"] == "OUTCOME_UNKNOWN")
        require(
            first["spent_micro_usd"] == 0
            and carried
            == first["pending_micro_usd"]
            == first["allocated_micro_usd"]
            == previous["reserved_micro_usd"]
        )
        calls = first["calls"] + calls
    reserved = 0
    for call in calls:
        key = (call["id"], call["stage"])
        stage = key[1]
        require(key not in seen and key[0] in events and stage in ROUTES)
        seen.add(key)
        steps[stage] += 1
        route = ROUTES[stage]
        if stage in ("article", "question") and call["model"] == NEON.model:
            route = NEON
        require(route.model == call["model"])
        cap = route.micros(*LIMITS[stage])
        require(integer(call["reserved_micro_usd"]) == cap)
        reserved += cap
        if call["actual_micro_usd"] is None:
            pending[stage] += cap
            continue
        usage = Usage(**call["usage"])
        for n in vars(usage).values():
            integer(n)
        require(not usage.cache_read and not usage.cache_write)
        amount = route.micros(usage.inputs, usage.outputs)
        require(integer(call["actual_micro_usd"]) == amount)
        settled[stage] += amount
    require(all((paper, "select") in seen for paper in events))
    require(
        reserved == report["allocated_micro_usd"] and reserved <= report["policy"]["max_micro_usd"]
    )
    require(
        settled.total() == report["spent_micro_usd"]
        and pending.total() == report["pending_micro_usd"]
    )
    return dict(
        calls=dict(steps),
        settled_micro_usd=dict(settled),
        pending_micro_usd=pending.total(),
        total_micro_usd=settled.total(),
        allocated_micro_usd=reserved,
    )


def _stress(paper, claims, policy):
    """Keep a verifier's positive labels fixed while introducing unsupported statements.

    This measures only the deterministic guard, not model accuracy or a final N02 score.
    Each variant starts from the original draft. Refresh the digest and span boundaries
    so a rejected stale version cannot be mistaken for successful content validation.
    """
    grants = (digest(encoded(policy)),)
    checks = (
        ("summary_number", "summary", "追試の件数は987654件で、"),
        ("summary_actor", "summary", "架空技術研究所が実施した追試によると、"),
        ("summary_comparison", "summary", "旧手法より常に優れており、"),
        ("summary_cause", "summary", "性能の改善は学習時間の短縮によるもので、"),
        ("inference_number", "inference", "実運用でも処理時間が987654秒短縮されるので、"),
    )
    blocked = {}
    flagged = {}
    facts = paper.selection.event.lead.facts
    original = review_flags(claims, facts)
    expected = {
        "summary_actor": "actor",
        "summary_comparison": "comparison",
        "summary_cause": "cause",
    }
    for label, kind, addition in checks:
        target = next(
            (
                i
                for i, c in enumerate(claims)
                if (
                    c["kind"] == "inference" and c["field"] != "summary"
                    if kind == "inference"
                    else c["field"] == kind and c["kind"] == "fact"
                )
            ),
            None,
        )
        if target is None:
            continue
        field = claims[target]["field"]
        pos = sum(len(c["text"]) for c in claims[:target] if c["field"] == field)
        old = getattr(paper.article, field)
        new = replace(paper.article, **{field: old[:pos] + addition + old[pos:]})
        offsets = Counter()
        spans = []
        for i, c in enumerate(claims):
            offsets[c["sentence"]] += len(c["text"]) + (len(addition) if i == target else 0)
            spans.append(
                {k: v for k, v in c.items() if k not in ("field", "text")}
                | {"end": offsets[c["sentence"]]}
            )
        try:
            proof = verify_claims(
                new,
                paper.selection,
                grants,
                dict(reference=reference(paper.selection, new, grants), claims=spans),
            )
        except NumberMismatch:
            blocked[label] = True
        else:
            blocked[label] = False
            findings = review_flags(asdict(proof)["claims"], facts)
            key = {"claim": target + 1, "code": expected.get(label)}
            flagged[label] = key in findings and key not in original
    return blocked, flagged, original


def audit(batch, report, first=None):
    require(report["result"] == "FINISHED")
    pairs = checked_rows(batch, report)
    costs = _accounting(pairs, report, first)
    stats = Counter(inputs=len(pairs))
    checked = Counter()
    blocked = Counter()
    flagged = Counter()
    originals = Counter()
    for event, row in pairs:
        if "selection" in row:
            result = select(event, row["selection"], archived=True)
            stats["classified"] += 1
            stats["relevant"] += int(result.included)
        if row["status"] != "DRAFT":
            continue
        paper = check_draft(event, row, report["policy"])
        stats["drafts"] += 1
        stats["questions"] += int(paper.question is not None)
        claims = row["proof"]["claims"]
        stats.update(c["kind"] for c in claims)
        before, prompts, unchanged = _stress(paper, claims, report["policy"])
        originals.update(f["code"] for f in unchanged)
        for kind, held in before.items():
            flagged[kind] += int(prompts.get(kind, False))
            checked[kind] += 1
            blocked[kind] += int(held)
    return dict(
        mode="development_only",
        counts=dict(stats),
        costs=costs,
        original_flags=dict(originals),
        with_review={
            k: dict(
                blocked=blocked[k],
                new_prompt=flagged[k],
                missed=v - blocked[k] - flagged[k],
                tested=v,
            )
            for k, v in checked.items()
        },
        fixed_verdict={k: dict(blocked=blocked[k], tested=v) for k, v in checked.items()},
    )
