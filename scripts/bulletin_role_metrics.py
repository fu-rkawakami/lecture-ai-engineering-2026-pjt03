"""Recompute writer/judge results offline. Answers stay offline."""

import argparse
import json
from collections import Counter
from pathlib import Path

from scripts.bulletin_fidelity_metrics import _flags, _grade_control, _score
from scripts.bulletin_metrics import PASS, _classify, _truth, _verified_rows
from scripts.bulletin_roles import ARMS, request_plan


def replay(previous):
    """Keep the old token counts fixed. This is not a new test of article quality."""
    if previous["kind"] != "bulletin-fidelity-20261223":
        raise ValueError("expected source audit")
    rows = _verified_rows(previous)
    if (
        len(rows) != 24
        or {r["slot"] for r in rows} != set(range(24))
        or len(set(previous["pins"])) != 24
    ):
        raise ValueError("incomplete audit")
    estimates = {}
    for arm in ARMS:
        totals = Counter()
        plan = request_plan(control=False)
        for row in rows:
            if row["slot"] >= 12:
                continue
            for step, m in row["steps"].items():
                if step != "select" and not step.startswith("basis_"):
                    continue
                if step.endswith("_audit"):
                    continue
                route, _ = plan[step.replace("basis_", arm + "_")]
                price = route.micros(m["inputs"], m["visible"] + m["thinking"])
                if arm == "current" and price != m["micros"]:
                    raise ValueError("price mismatch")
                totals[route.provider] += price
        estimates[arm] = totals
    return estimates


def costs(rows):
    """Charge shared selection once per standalone estimate, once overall for the test."""
    total = Counter()
    estimates = {arm: Counter() for arm in ARMS}
    stages = {arm: {step: Counter() for step in ("article", "check")} for arm in ARMS}
    for row in rows:
        control = row["slot"] >= 12
        plan = request_plan(control=control)
        if not set(row["steps"]) <= plan.keys():
            raise ValueError("unexpected request")
        required = plan.keys() if control else {"select"}
        if not required <= row["steps"].keys():
            raise ValueError("missing receipt")
        for step, m in row["steps"].items():
            route, bounds = plan[step]
            if any(
                type(m[k]) is not int or m[k] < 0
                for k in ("inputs", "visible", "thinking", "micros")
            ):
                raise ValueError("invalid usage")
            value = route.micros(m["inputs"], m["visible"] + m["thinking"])
            if value != m["micros"] or value > route.micros(*bounds):
                raise ValueError("billing mismatch")
            total[route.provider] += value
            if control or step.endswith("_audit"):
                continue
            for arm in ARMS:
                if step == "select" or step.startswith(arm + "_"):
                    estimates[arm][route.provider] += value
                if step.startswith(arm + "_"):
                    stages[arm][step.split("_")[-1]].update(
                        calls=1,
                        repairs=int("_repair_" in step),
                        thinking=m["thinking"],
                        visible=m["visible"],
                        micros=value,
                        at_limit=int(m["thinking"] + m["visible"] == bounds[1]),
                        thinking_at_limit=m["thinking"]
                        if m["thinking"] + m["visible"] == bounds[1]
                        else 0,
                    )
    return dict(total=total, estimates=estimates, stages=stages)


def summarize(rows):
    idx = {r["slot"]: r for r in rows}
    if len(rows) != 24 or set(idx) != set(range(24)) or any(r["status"] != "ok" for r in rows):
        raise ValueError("incomplete trial")
    real = [idx[i]["result"] for i in range(12)]
    controls = list(zip([idx[i]["result"] for i in range(12, 24)], _truth(), strict=True))
    report = dict(
        costs=costs(rows),
        audit_controls=Counter(
            _grade_control(r["audit"], wrong, change) for r, (wrong, change) in controls
        ),
    )
    clean = {}
    audited = {}
    for arm in ARMS:
        cases = {i: r[arm] for i, r in enumerate(real) if isinstance(r, dict)}
        reasons = Counter(r[arm]["final"] if isinstance(r, dict) else r for r in real)
        passed = {i for i, r in cases.items() if r["final"] == PASS}
        audited[arm] = {i: v for i, r in cases.items() if (v := _flags(r["last"])) is not None}
        clean[arm] = {i for i in passed if i in audited[arm] and _score([audited[arm][i]])["clean"]}
        report[arm] = dict(
            controls=Counter(_classify(r[arm], wrong, change) for r, (wrong, change) in controls),
            first_pass=sum(r["initial"] == PASS for r in cases.values()),
            reasons=reasons,
            passed=len(passed),
            clean_pass=len(clean[arm]),
            unaudited_pass=len(passed - audited[arm].keys()),
            flagged_pass=len(passed & audited[arm].keys()) - len(clean[arm]),
            audited=_score(list(audited[arm].values())),
            limit_audits=_score(
                [flags for i, flags in audited[arm].items() if cases[i]["final"] == "OUTPUT_LIMIT"]
            ),
        )
    matched = audited["current"].keys() & audited["swapped"].keys()
    report["paired"] = {arm: _score([audited[arm][i] for i in matched]) for arm in ARMS}
    report["gained"] = len(clean["swapped"] - clean["current"])
    report["lost"] = len(clean["current"] - clean["swapped"])
    report["qualification"] = qualify(report)
    return report


def qualify(report):
    """Screen for rollout. Never change production from an offline report."""
    old, new = (report[arm] for arm in ARMS)
    matched = report["paired"]

    def controls_ok(counter):
        return (
            counter.get("detected", 0) == 6
            and counter.get("accepted", 0) >= 5
            and not counter.get("invalid")
        )

    charges = report["costs"]["estimates"]
    old_cost, new_cost = (sum(charges[arm].values()) for arm in ARMS)
    old_n, new_n = old["clean_pass"], new["clean_pass"]
    checks = dict(
        controls=controls_ok(new["controls"])
        and controls_ok(report["audit_controls"])
        and new["controls"].get("accepted", 0) >= old["controls"].get("accepted", 0),
        matched=matched["current"]["n"] > 0
        and matched["swapped"]["clean"] >= matched["current"]["clean"],
        safety=new["unaudited_pass"] == 0 and new["flagged_pass"] <= old["flagged_pass"],
        supply=new_n >= old_n and new_n > 0,
        cost=not old_n or new_cost * old_n <= old_cost * new_n,
        improvement=new_n > old_n or new_cost < old_cost,
    )
    return {**checks, "eligible": all(checks.values())}


def evaluate(record, previous):
    if (
        record["kind"] != "bulletin-roles-20261223"
        or previous["kind"] != "bulletin-fidelity-20261223"
        or record["pins"] != previous["pins"]
        or len(set(record["pins"])) != 24
    ):
        raise ValueError("expected same fixed cases")
    _verified_rows(previous)
    return summarize(_verified_rows(record))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trial", type=Path, nargs="?")
    parser.add_argument("previous", type=Path)
    args = parser.parse_args()
    previous = json.loads(args.previous.read_bytes())
    report = (
        evaluate(json.loads(args.trial.read_bytes()), previous) if args.trial else replay(previous)
    )
    print(json.dumps(report, indent=2))
