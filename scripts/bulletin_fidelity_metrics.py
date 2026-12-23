"""Score source fidelity on comparable drafts. Input contains no article or source text."""

import argparse
import json
from collections import Counter
from pathlib import Path

from scripts.bulletin_accuracy import FIELDS, ISSUES, LABELS
from scripts.bulletin_metrics import PASS, _truth, _verified_rows

ARMS = ("base", "basis")


def _flags(audit):
    if audit is None or audit == {"invalid": True}:
        return None
    flags = audit["flags"]
    if (
        not flags
        or any(field not in FIELDS or v not in LABELS for field, v in flags)
        or all(v == "comment" for _, v in flags)
    ):
        raise ValueError("invalid verdicts")
    return flags


def _score(items):
    findings = Counter()
    fields = Counter()
    factual_by_field = Counter()
    supported = 0
    clean = 0
    for flags in items:
        flagged = False
        for field, label in flags:
            if label != "comment":
                factual_by_field[field] += 1
            if label == "supported":
                supported += 1
            elif label in ISSUES:
                flagged = True
                fields[field] += 1
                findings[label] += 1
        clean += int(not flagged)
    return dict(
        n=len(items),
        clean=clean,
        supported=supported,
        factual=supported + findings.total(),
        issues=dict(findings),
        fields=dict(fields),
        factual_by_field=dict(factual_by_field),
    )


def _paired(group):
    ids = group["base"].keys() & group["basis"].keys()
    clean = {k: {i for i in ids if _score([group[k][i]])["clean"]} for k in ARMS}
    return dict(
        n=len(ids),
        gained=len(clean["basis"] - clean["base"]),
        lost=len(clean["base"] - clean["basis"]),
        **{arm: _score([group[arm][i] for i in sorted(ids)]) for arm in ARMS},
    )


def _grade_control(result, wrong, change):
    flags = _flags(result)
    if flags is None:
        return "invalid"
    findings = {(field, i) for i, (field, label) in enumerate(flags) if label in ISSUES}
    if wrong:
        if change in findings:
            return "detected"
        return "other" if findings else "miss"
    return "false_hold" if findings else "accepted"


def _repairs(real, arm):
    changes = Counter()
    for row in real:
        if arm + "_repair_article" not in row["steps"]:
            continue
        item = row["result"]
        if not isinstance(item, dict):
            changes["unscored"] += 1
            continue
        before, after = (_flags(item[arm][p]) for p in ("first", "last"))
        if before is None or after is None:
            changes["unscored"] += 1
            continue
        start, end = ("clean" if _score([v])["clean"] else "flagged" for v in (before, after))
        changes[start + "_to_" + end] += 1
    return dict(changes)


def score(rows):
    by_id = {r["slot"]: r for r in rows}
    if len(rows) != 24 or set(by_id) != set(range(24)) or any(r["status"] != "ok" for r in rows):
        raise ValueError("incomplete trial")
    truth = list(_truth())
    if len(truth) != 12:
        raise ValueError("control size")
    grades = Counter(
        _grade_control(by_id[12 + i]["result"], wrong, change)
        for i, (wrong, change) in enumerate(truth)
    )
    costs = Counter()
    for r in rows:
        for name, meter in r["steps"].items():
            costs[name.split("_")[-1]] += meter["micros"]
    real = [by_id[i] for i in range(12)]
    result = dict(
        controls=dict(grades), costs=dict(costs), repairs={arm: _repairs(real, arm) for arm in ARMS}
    )
    for phase, decision in (("first", "initial"), ("last", "final")):
        all_audits = {arm: {} for arm in ARMS}
        passes = {arm: {} for arm in ARMS}
        stats = {}
        for arm in ARMS:
            reasons = Counter()
            missing = invalid = 0
            for i in range(12):
                item = by_id[i]["result"]
                if not isinstance(item, dict):
                    reasons[item] += 1
                    missing += 1
                    continue
                case = item[arm]
                reasons[case[decision]] += 1
                flags = _flags(case[phase])
                if flags is None:
                    if case[phase] is None:
                        missing += 1
                    else:
                        invalid += 1
                    continue
                all_audits[arm][i] = flags
                if case[decision] == PASS:
                    passes[arm][i] = flags
            stats[arm] = dict(
                reasons=dict(reasons),
                missing=missing,
                invalid=invalid,
                audited=_score(list(all_audits[arm].values())),
                passed=_score(list(passes[arm].values())),
            )
        result[phase] = dict(**stats, paired=_paired(all_audits), paired_passed=_paired(passes))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trial", type=Path)
    parser.add_argument("previous", type=Path)
    args = parser.parse_args()
    trial = json.loads(args.trial.read_bytes())
    previous = json.loads(args.previous.read_bytes())
    if (
        trial["kind"] != "bulletin-fidelity-20261223"
        or previous["kind"] != "bulletin-stages-20261223"
        or trial["pins"] != previous["pins"]
        or len(set(trial["pins"])) != 24
    ):
        parser.error("expected same fixed sources and controls")
    _verified_rows(previous)
    print(json.dumps(score(_verified_rows(trial)), indent=2))
