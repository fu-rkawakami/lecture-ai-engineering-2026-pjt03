"""Development-only paired comparisons of verification prompts or models.

No provider access here. The caller supplies a single draft and explicitly authorized
transport. Keep the paired requests in memory, and attach labels only after scoring.
"""

from datetime import date

from pjt03.adapters.models import response_format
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
from pjt03.run_control.costs import ROUTES

ARMS = {"before": date(2026, 12, 23), "after": date(2026, 12, 24)}
MODEL_ARMS = {"sol": ROUTES["check"], "luna": ROUTES["select"]}
LIMITS = (12288, 8192)
_HEX = frozenset("0123456789abcdef")
_METER_KEYS = frozenset({"inputs", "visible", "thinking", "micros", "cap"})
_MODEL_METER_KEYS = _METER_KEYS | {"model", "request_digest", "effort", "schema"}


def _fields(selection, draft, grants):
    return dict(
        reference=reference(selection, draft, grants),
        sentences=sentences(draft),
        criteria=criteria(selection, draft),
    )


def requests(selection, draft, grants):
    """Build both sides before any send. Fail the pair if either input won't fit."""
    fields = _fields(selection, draft, grants)
    pair = {
        name: inputs(selection.event, "check", daily=True, early=True, edition=day, **fields)
        for name, day in ARMS.items()
    }
    if pair["before"][1] != pair["after"][1] or pair["before"][0] == pair["after"][0]:
        raise Hold("PAIR_MISMATCH")
    return pair


def model_requests(selection, draft, grants, edition):
    """Build identical inputs. Both sends require stage="check", including Luna."""
    fields = _fields(selection, draft, grants)
    pair = {
        name: inputs(selection.event, "check", daily=True, early=True, edition=edition, **fields)
        for name in MODEL_ARMS
    }
    if pair["sol"] != pair["luna"]:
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


def _is_digest(value):
    return type(value) is str and len(value) == 64 and all(c in _HEX for c in value)


def _summarize(rows, arms, *, controls=None, model_bound=False):
    from pjt03.evaluation import integer, ratio, require

    rows = list(rows)
    slots = {integer(r["slot"]) for r in rows}
    require(len(slots) == len(rows))
    if model_bound:
        require(controls is not None)
    if controls is not None:
        require(set(controls) == slots)
        require(all(field in (None, "summary", "explanation") for field in controls.values()))
    meter_keys = _MODEL_METER_KEYS if model_bound else _METER_KEYS
    for row in rows:
        require(set(row["arms"]) == set(arms))
        if model_bound:
            require(set(row["steps"]) == set(arms))
        digests = set()
        for name in arms:
            meter = row["steps"][name]
            require(set(meter) == meter_keys and meter["cap"] == LIMITS[1])
            if model_bound:
                require(_is_digest(meter["request_digest"]))
                digests.add(meter["request_digest"])
        if model_bound:
            require(len(digests) == 1)
    report = {}
    for name, route in arms.items():
        completed = passed = errors = missed = correct = false_alarms = 0
        limits = unknown_labels = 0
        totals = dict(inputs=0, visible=0, thinking=0, micros=0)
        for row in rows:
            arm, meter = row["arms"][name], row["steps"][name]
            if model_bound:
                require(type(meter["model"]) is str and meter["model"] == route.model)
                require(meter["effort"] == route.effort == "high")
                require(meter["schema"] == response_format(route, stage="check")["name"])
            for k in totals:
                totals[k] += integer(meter[k])
            tokens = meter["visible"] + meter["thinking"]
            require(tokens <= LIMITS[1] and meter["inputs"] <= LIMITS[0])
            require(meter["micros"] == route.micros(meter["inputs"], tokens))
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


def summarize(rows, *, controls=None):
    """Score one cohort of paired calls. Exclude missing drafts upstream, never failed checks.

    controls, if supplied, maps slot to the edited field (None for a correct control).
    The controller must verify both receipts against the same request and model first.
    """
    return _summarize(rows, dict.fromkeys(ARMS, ROUTES["check"]), controls=controls)


def summarize_models(rows, *, controls):
    """Score one cohort of paired model calls with model- and request-bound step receipts.

    controls maps slot to the edited field (None for a correct control) and is required.
    Record model, effort and schema from the actual wire payload. request_digest is
    the 64-hex digest of the common input, excluding model-specific settings.
    """
    return _summarize(rows, MODEL_ARMS, controls=controls, model_bound=True)
