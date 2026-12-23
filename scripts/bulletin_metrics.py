"""Score blinded development trials from counters only. No article bodies or API calls."""

from collections import Counter
from statistics import median

from scripts.editorial_controls import controls

PASS = "REVIEW_REQUIRED"
ARMS = ("base", "length", "basis", "partial")


def _classify(result, wrong, changed):
    if result.get("invalid"):
        return "invalid"
    if result["reason"] == "NUMBER_MISMATCH":
        return "numeric"
    if result["reason"] == PASS:
        return "miss" if wrong else "accepted"
    if not wrong:
        return "false_hold"
    return "detected" if (result.get("field"), result.get("sentence")) == changed else "other_hold"


def _truth():
    """Locate the single altered sentence after evaluation, without tagging model inputs."""
    from pjt03.editorial.claims import sentences

    examples = controls()
    original = {sel.event.event_id: d for _, wrong, sel, d in examples if not wrong}
    for _, wrong, sel, d in examples:
        before = sentences(original[sel.event.event_id])
        differences = [
            (x["field"], x["sentence"]) for x, y in zip(before, sentences(d), strict=True) if x != y
        ]
        if len(differences) != int(wrong):
            raise ValueError("control change")
        yield wrong, differences[0] if wrong else None


def _cost(steps, arm, targeted):
    # Standalone cost if this policy ran alone. Include the shared selection once.
    total = steps["select"]["micros"]
    for name, meter in steps.items():
        use = arm
        if arm == "partial" and not (targeted and "_repair_" in name):
            use = "basis"
        if name.startswith(use + "_"):
            total += meter["micros"]
    return total


def summarize(rows):
    """Require one result per slot. A hold, a failed check and a missing slot are distinct."""
    results = {row["slot"]: row for row in rows}
    if len(rows) != 24 or set(results) != set(range(24)) or any(r["status"] != "ok" for r in rows):
        raise ValueError("incomplete trial")
    real = [results[i] for i in range(12)]
    truth = list(_truth())
    if len(truth) != 12:
        raise ValueError("control size")
    report = {"arms": {}, "changes": {}, "controls": {}, "judge_pairs": {}, "actual_micros": {}}
    for provider in ("openai", "google"):
        report["actual_micros"][provider] = sum(
            m["micros"]
            for r in rows
            for k, m in r["steps"].items()
            if (k.endswith("_article")) == (provider == "google")
        )
    previous = None
    passes = {}
    for arm in ARMS:
        initial, final = Counter(), Counter()
        sizes = []
        passed = set()
        total = 0
        for r in real:
            case = r["result"]
            selected = isinstance(case, dict)
            if selected:
                values = case[arm]
                initial[values["initial"]] += 1
                final[values["final"]] += 1
                if values["final"] == PASS:
                    passed.add(r["slot"])
                # A localized repair replays the basis draft without issuing a second check.
                first = case["basis"] if arm == "partial" else values
                if first.get("initial_chars"):
                    sizes.append(first["initial_chars"])
            else:
                initial[case] += 1
                final[case] += 1
            total += _cost(r["steps"], arm, selected and case["basis"]["targeted"])
        report["arms"][arm] = dict(
            initial=dict(initial),
            final=dict(final),
            micros=total,
            per_pass_micros=round(total / len(passed)) if passed else None,
            initial_measured=len(sizes),
            median_chars=median(sizes) if sizes else None,
        )
        if previous is not None:
            report["changes"][arm] = dict(
                gained=len(passed - previous), lost=len(previous - passed)
            )
        passes[arm] = passed
        previous = passed
    selected = [r["result"] for r in real if isinstance(r["result"], dict)]
    target = [case for case in selected if case["basis"]["targeted"]]
    report["repairs"] = {"eligible": len(target)}
    for arm in ("basis", "partial"):
        report["repairs"][arm] = dict(
            compared=sum("outside_edits" in c[arm] for c in target),
            outside_edits=sum(c[arm].get("outside_edits", 0) for c in target),
            passed=sum(c[arm]["final"] == PASS for c in target),
        )
    paired = [c for c in selected if "judge" in c]
    report["judge_pairs"] = dict(
        matched=len(paired),
        before=sum(c["partial"]["final"] == PASS for c in paired),
        after=sum(c["judge"]["reason"] == PASS for c in paired),
        invalid=sum(bool(c["judge"].get("invalid")) for c in paired),
        gained=sum(c["partial"]["final"] != PASS and c["judge"]["reason"] == PASS for c in paired),
        lost=sum(c["partial"]["final"] == PASS and c["judge"]["reason"] != PASS for c in paired),
    )
    for variant in ("old", "new"):
        grades = Counter(
            _classify(results[12 + i]["result"][variant], wrong, change)
            for i, (wrong, change) in enumerate(truth)
        )
        report["controls"][variant] = dict(grades)
    # The generation-only change retains the old judge. Compare directly with
    # the deployed baseline, not with the intermediate length-only experiment.
    baseline, candidate = report["arms"]["base"], report["arms"]["basis"]
    kept_judge = report["controls"]["old"]
    gained = len(passes["basis"] - passes["base"])
    lost = len(passes["base"] - passes["basis"])
    controls_ok = (
        kept_judge.get("detected", 0) == 6
        and kept_judge.get("accepted", 0) >= 5
        and not kept_judge.get("invalid")
    )
    initial_ok = candidate["initial"].get(PASS, 0) >= baseline["initial"].get(PASS, 0)
    cost_ok = bool(passes["basis"]) and (
        not passes["base"]
        or candidate["micros"] * len(passes["base"]) <= baseline["micros"] * len(passes["basis"])
    )
    report["recommendation"] = dict(
        gained=gained,
        lost=lost,
        controls_ok=controls_ok,
        initial_ok=initial_ok,
        cost_ok=cost_ok,
        promote=gained > 0 and not lost and controls_ok and initial_ok and cost_ok,
    )
    return report


def revision_summary(rows):
    """Score only pairs that received the same original finding, with failures retained."""
    if (
        len(rows) != 6
        or {r["slot"] for r in rows} != set(range(6))
        or any(r["status"] != "ok" for r in rows)
    ):
        raise ValueError("incomplete revision trial")
    pairs = [r for r in rows if r["result"]["basis"]["targeted"]]
    report = {"eligible": len(pairs)}
    for arm in ("basis", "partial"):
        values = [r["result"][arm] for r in pairs]
        report[arm] = dict(
            final=dict(Counter(v["final"] for v in values)),
            measured=sum("outside_edits" in v for v in values),
            outside_edits=sum(v.get("outside_edits", 0) for v in values),
            micros=sum(
                m["micros"]
                for r in pairs
                for k, m in r["steps"].items()
                if k.startswith(arm + "_repair_")
            ),
        )
    return report


def _verified_rows(record):
    from dataclasses import asdict

    from pjt03.common.config import digest, encoded
    from scripts.editorial_controls import revision_examples

    metadata = {k: v for k, v in record.items() if k != "sha256"}
    if digest(encoded(metadata)) != record["sha256"]:
        raise ValueError("record changed")
    if record["kind"] in (
        "bulletin-stages-20261223",
        "bulletin-fidelity-20261223",
        "bulletin-roles-20261223",
        "bulletin-caps-20261223",
    ):
        start = 12
        samples = [(s, d) for _, _, s, d in controls()]
    elif record["kind"] == "bulletin-revision-20261223":
        start = 0
        samples = list(revision_examples())
    else:
        raise ValueError("unexpected record")
    expected = []
    for sel, draft in samples:
        lead = sel.event.lead
        payload = [
            lead.title,
            list(lead.facts),
            lead.announcement.product,
            sel.primary,
            sel.topic,
            sel.reason,
            asdict(draft),
        ]
        expected.append(digest(encoded(payload)))
    if record["pins"][start:] != expected:
        raise ValueError("control mismatch")
    return record["rows"]


if __name__ == "__main__":
    import argparse
    import json
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trial", type=Path)
    parser.add_argument("revision", type=Path)
    args = parser.parse_args()
    trial = json.loads(args.trial.read_bytes())
    revision = json.loads(args.revision.read_bytes())
    if (
        trial["kind"] != "bulletin-stages-20261223"
        or revision["kind"] != "bulletin-revision-20261223"
    ):
        parser.error("supply the stage trial followed by the revision trial")
    print(
        json.dumps(
            dict(
                stages=summarize(_verified_rows(trial)),
                repair=revision_summary(_verified_rows(revision)),
            ),
            indent=2,
        )
    )
