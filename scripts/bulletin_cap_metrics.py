"""Score the paired output-limit trial from private counters, without API access."""

import argparse
import json
from collections import Counter
from pathlib import Path

from scripts.bulletin_caps import LIMITS, request_plan
from scripts.bulletin_fidelity_metrics import _flags, _score
from scripts.bulletin_metrics import PASS, _classify, _truth, _verified_rows


def _meter(row, total, estimates):
    control = row["slot"] >= 12
    plan = request_plan(control=control)
    steps = row["steps"]
    required = plan.keys() if control else {"select"}
    if not required <= steps.keys() <= plan.keys():
        raise ValueError("unexpected requests")
    for label, m in steps.items():
        route, (inputs, cap) = plan[label]
        if any(
            type(m[k]) is not int or m[k] < 0
            for k in ("inputs", "thinking", "visible", "micros", "cap")
        ):
            raise ValueError("invalid receipt")
        out = m["thinking"] + m["visible"]
        value = route.micros(m["inputs"], out)
        if (
            m["cap"] != cap
            or out > cap
            or value != m["micros"]
            or value > route.micros(inputs, cap)
        ):
            raise ValueError("inconsistent receipt")
        total[route.provider] += value
        if control or label.endswith("_audit"):
            continue
        for arm in LIMITS:
            if label in ("article", "select") or label.startswith(arm + "_"):
                estimates[arm][route.provider] += value


def summarize(rows):
    by_id = {r["slot"]: r for r in rows}
    if len(rows) != 24 or set(by_id) != set(range(24)) or any(r["status"] != "ok" for r in rows):
        raise ValueError("incomplete trial")
    total = Counter()
    estimates = {arm: Counter() for arm in LIMITS}
    for row in rows:
        _meter(row, total, estimates)
    clean = {arm: set() for arm in LIMITS}
    paired = []
    for i in range(12):
        row = by_id[i]
        result = row["result"]
        if not isinstance(result, dict):
            if result != "EXCLUDED" or set(row["steps"]) != {"select"}:
                raise ValueError("inconclusive selection")
            continue
        checks = {arm for arm in LIMITS if arm + "_check" in row["steps"]}
        if (checks and checks != set(LIMITS)) or result["low"]["first"] != result["high"]["first"]:
            raise ValueError("unpaired draft")
        if checks:
            if not {"article", "initial_audit"} <= row["steps"].keys():
                raise ValueError("missing shared request")
            paired.append(i)
        for arm in LIMITS:
            case = result[arm]
            if case["final"] == PASS:
                if not checks:
                    raise ValueError("unverified pass")
                flags = _flags(case["last"])
                if flags and _score([flags])["clean"]:
                    clean[arm].add(i)
    report = dict(
        total=total,
        estimates=estimates,
        paired=len(paired),
        gained=len(clean["high"] - clean["low"]),
        lost=len(clean["low"] - clean["high"]),
    )
    truth = list(_truth())
    if len(truth) != 12:
        raise ValueError("control count")
    for arm in LIMITS:
        initial = Counter(by_id[i]["result"][arm]["initial"] for i in paired)
        final = Counter()
        verified = []
        for i in range(12):
            r = by_id[i]["result"]
            reason = r[arm]["final"] if isinstance(r, dict) else r
            final[reason] += 1
            if reason == PASS and (flags := _flags(r[arm]["last"])):
                verified.append(flags)
        controls = Counter(
            _classify(by_id[i + 12]["result"][arm], wrong, change)
            for i, (wrong, change) in enumerate(truth)
        )
        outputs = [
            by_id[i]["steps"][arm + "_check"]["visible"]
            + by_id[i]["steps"][arm + "_check"]["thinking"]
            for i in paired
        ]
        report[arm] = dict(
            initial=initial,
            final=final,
            audited_pass=_score(verified),
            controls=controls,
            above_8192=sum(v > 8192 for v in outputs),
            at_limit=outputs.count(LIMITS[arm]),
        )
    report["after_limit"] = dict(
        Counter(
            by_id[i]["result"]["high"]["initial"]
            for i in paired
            if by_id[i]["result"]["low"]["initial"] == "OUTPUT_LIMIT"
        )
    )
    return report


def evaluate(record, prior):
    if (
        record["kind"] != "bulletin-caps-20261223"
        or prior["kind"] != "bulletin-roles-20261223"
        or record["pins"] != prior["pins"]
        or len(set(record["pins"])) != 24
    ):
        raise ValueError("expected identical sources and controls")
    _verified_rows(prior)
    return summarize(_verified_rows(record))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trial", type=Path)
    parser.add_argument("prior", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            evaluate(json.loads(args.trial.read_bytes()), json.loads(args.prior.read_bytes())),
            indent=2,
        )
    )
