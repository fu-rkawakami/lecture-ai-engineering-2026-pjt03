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


_VALIDATION_LABELS = {
    "NUMBER_MISMATCH": "数値・単位",
    "DATE_ROLE_MISMATCH": "日付の用途",
    "UNCHECKED_TEXT": "照合範囲",
    "BAD_REFERENCE": "参照番号",
    "REVISION_MISMATCH": "版の不一致",
    "EVIDENCE_REQUIRED": "出典",
    "MISSING_EVIDENCE_REF": "根拠番号なし",
    "HEADING_ONLY": "見出しだけでは根拠不足",
    "PREMISE_REQUIRED": "考察の前提",
    "INVALID_OUTPUT": "応答形式",
    "OTHER": "その他",
}


def validation_counts(rows, checked):
    """One primary reason per final machine hold. Never persist model text."""
    counts = {}
    for row in rows:
        if _outcome(row, checked) != "validation_hold":
            continue
        reason = row.get("reason")
        gap = row.get("evidence_gap")
        if reason == "EVIDENCE_REQUIRED" and gap in ("MISSING_EVIDENCE_REF", "HEADING_ONLY"):
            reason = gap
        detail = row.get("number_check")
        if (
            reason == "NUMBER_MISMATCH"
            and isinstance(detail, dict)
            and detail.get("category") == "DATE_ROLE_MISMATCH"
        ):
            reason = "DATE_ROLE_MISMATCH"
        if not isinstance(reason, str) or reason not in _VALIDATION_LABELS:
            reason = "OTHER"
        counts[reason] = counts.get(reason, 0) + 1
    return counts


def validation_text(counts, total):
    """Reject partial, inconsistent or legacy records. Render only trusted labels."""
    if type(total) is not int or not isinstance(counts, dict):
        return None
    if (
        any(k not in _VALIDATION_LABELS or type(v) is not int or v <= 0 for k, v in counts.items())
        or sum(counts.values()) != total
    ):
        return None
    return (
        "、".join(
            f"{title} {counts[key]}件" for key, title in _VALIDATION_LABELS.items() if key in counts
        )
        or "なし"
    )
