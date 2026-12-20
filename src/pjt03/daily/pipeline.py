"""Final selection pass, one outcome per event, separate from live operator actions."""

OUTCOMES = (
    "excluded",
    "selection_hold",
    "deferred",
    "generation_hold",
    "judge_hold",
    "validation_hold",
    "check_error",
    "passed",
)
FIELDS = (*OUTCOMES, "repaired", "repaired_passed", "previous")


def _outcome(row, checked):
    match row["status"]:
        case "DRAFT":
            return "passed"
        case "EXCLUDED":
            return "excluded"
        case "DEFERRED":
            return "deferred"
    if not row.get("selection"):
        return "selection_hold"
    if row.get("check_origin") == "judge":
        return "judge_hold"
    if row.get("check_origin") == "validation":
        return "validation_hold"
    # An interrupted check or an unsuccessful rewrite is not an AI verdict.
    return "check_error" if row["event_id"] in checked else "generation_hold"


def summarize(rows, checked, previous, *, resumed=()):
    counts = dict.fromkeys(FIELDS, 0)
    counts["previous"] = previous
    # The night job excludes all saved NEWS from selection on resume.
    # A rejection frees a slot but never changes a past model verdict.
    counts["passed"] = len(resumed)
    counts["repaired"] = counts["repaired_passed"] = sum(
        r["night_pass"]["repaired"] for r in resumed
    )
    for row in rows:
        key = _outcome(row, checked)
        counts[key] += 1
        if "auto_repair" in row:
            counts["repaired"] += 1
            counts["repaired_passed"] += int(key == "passed")
    return counts


def measured(night):
    """Older records lack the stage of a hold. Never reconstruct it from total holds."""
    data = night.get("pipeline")
    if night.get("state") not in ("DONE", "PARTIAL") or not isinstance(data, dict):
        return None
    if any(type(data.get(k)) is not int or data[k] < 0 for k in FIELDS):
        return None
    if data["repaired_passed"] > min(data["repaired"], data["passed"]):
        return None
    held = data["judge_hold"] + data["validation_hold"] + data["check_error"]
    if data["repaired"] - data["repaired_passed"] > held:
        return None
    return {key: data[key] for key in FIELDS}
