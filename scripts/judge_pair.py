"""Development-only comparison of the two owner verification instructions.

No provider access here. The caller supplies a single draft and explicitly authorized
transport. Keep the paired requests in memory, and attach labels only after scoring.
"""

from datetime import date

from pjt03.common.config import Hold
from pjt03.editorial.claims import (
    JudgeHold,
    NumberMismatch,
    criteria,
    reference,
    sentences,
    validated_claims,
    verify_claims,
)
from pjt03.editorial.paper_pilot import inputs

ARMS = {"before": date(2026, 12, 23), "after": date(2026, 12, 24)}
LIMITS = (12288, 8192)


def requests(selection, draft, grants):
    """Build both sides before any send. Fail the pair if either input won't fit."""
    fields = dict(
        reference=reference(selection, draft, grants),
        sentences=sentences(draft),
        criteria=criteria(selection, draft),
    )
    pair = {
        name: inputs(selection.event, "check", daily=True, early=True, edition=day, **fields)
        for name, day in ARMS.items()
    }
    if pair["before"][1] != pair["after"][1] or pair["before"][0] == pair["after"][0]:
        raise Hold("PAIR_MISMATCH")
    return pair


def decision(selection, draft, grants, reply):
    """Never count truncated or malformed replies as detection or as a correct pass."""
    claims = tuple(validated_claims(draft, selection, grants, reply))
    flagged = sorted({c.field for c in claims if c.verdict in ("矛盾", "不足", "前提不足", "飛躍")})
    try:
        verify_claims(draft, selection, grants, reply)
    except JudgeHold:
        result = "judge_hold"
    except NumberMismatch:
        result = "number_hold"
    else:
        result = "pass"
    return dict(result=result, claims=len(claims), flagged=flagged)


def summarize(rows, *, controls=None):
    """Score one cohort of paired calls. Exclude missing drafts upstream, never failed checks.

    controls, if supplied, maps slot to the edited field (None for a correct control).
    The controller must verify both receipts against the same request and model first.
    """
    from pjt03.evaluation import integer, ratio, require
    from pjt03.run_control.costs import ROUTES

    rows = list(rows)
    slots = {integer(r["slot"]) for r in rows}
    require(len(slots) == len(rows))
    if controls is not None:
        require(set(controls) == slots)
        require(all(field in (None, "summary", "explanation") for field in controls.values()))
    for row in rows:
        require(set(row["arms"]) == set(ARMS))
    report = {}
    for name in ARMS:
        completed = passed = errors = missed = correct = false_alarms = 0
        limits = unknown_labels = 0
        totals = dict(inputs=0, visible=0, thinking=0, micros=0)
        for row in rows:
            arm, meter = row["arms"][name], row["steps"][name]
            require(set(meter) == set(totals) | {"cap"} and meter["cap"] == LIMITS[1])
            for k in totals:
                totals[k] += integer(meter[k])
            tokens = meter["visible"] + meter["thinking"]
            require(tokens <= LIMITS[1] and meter["inputs"] <= LIMITS[0])
            require(meter["micros"] == ROUTES["check"].micros(meter["inputs"], tokens))
            if arm["result"] == "invalid":
                limits += arm["reason"] == "OUTPUT_LIMIT"
                unknown_labels += int(controls is not None)
                continue
            require(arm["result"] in ("pass", "judge_hold", "number_hold"))
            require(meter["visible"] > 0 and integer(arm["claims"], 1) > 0)
            flagged = arm["flagged"]
            require(isinstance(flagged, list) and all(type(x) is str for x in flagged))
            if arm["result"] != "number_hold":
                require(bool(flagged) == (arm["result"] == "judge_hold"))
            completed += 1
            passed += arm["result"] == "pass"
            if controls is not None:
                field = controls[row["slot"]]
                if field is None:
                    correct += 1
                    false_alarms += bool(flagged)
                else:
                    errors += 1
                    missed += field not in flagged
        report[name] = dict(
            completed=ratio(completed, len(rows)),
            passed=ratio(passed, len(rows)),
            output_limits=limits,
            usage=totals,
        )
        if controls is not None:
            report[name].update(
                missed_field=ratio(missed, errors),
                false_alarm=ratio(false_alarms, correct),
                unscored=unknown_labels,
            )
    return report
