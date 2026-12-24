"""Final selection pass, one outcome per event, separate from live operator actions."""

from pjt03.editorial.selection import UNSAFE_TEXT_CODES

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


# Only these combinations can come from validated_claims. Never echo stored fields.
_PREMISE_FIELDS = {
    "significance": "注目する理由",
    "example": "活用例",
    "explanation": "解説",
    "focus": "着眼点",
    "discussion": "議論の問い",
    "related_note": "関連講義の視点",
}
_PREMISE_CAUSES = {
    "MISSING_PREMISE": "根拠とする事実の指定なし",
    "INFERENCE_REFERENCE": "別の考察を根拠に指定",
    "NO_SUMMARY_REFERENCE": "要約中の事実を参照していない",
    "NO_BODY_REFERENCE": "要約・詳細の事実を参照していない",
    "NOTE_AS_FACT": "考察を事実として分類",
}
_PREMISE_LABELS = {
    (field, category): f"{title}（{label}）"
    for field, title in _PREMISE_FIELDS.items()
    for category, label in _PREMISE_CAUSES.items()
    if category != "NOTE_AS_FACT" or field == "related_note"
}


def _premise_pair(diagnostic):
    if not isinstance(diagnostic, dict) or diagnostic.keys() != {"field", "category"}:
        return None
    field, category = diagnostic["field"], diagnostic["category"]
    if isinstance(field, str) and isinstance(category, str) and field in _PREMISE_FIELDS:
        return field, category
    return None


def premise_summary(reason, origin, diagnostic):
    pair = _premise_pair(diagnostic)
    if reason != "PREMISE_REQUIRED" or not pair:
        return None
    if origin == "judge" and pair[1] == "JUDGE_PREMISE":
        return f"{_PREMISE_FIELDS[pair[0]]}（考察を裏付ける事実が不足）"
    if origin == "validation":
        return _PREMISE_LABELS.get(pair)
    return None


def premise_view(row, reason):
    label = premise_summary(reason, row.get("check_origin"), row.get("premise_check"))
    return {"premise_summary": label} if label else {}


_TEXT_LABELS = {
    "UNSAFE_TEXT": "使用できない文字やリンク",
    "UNSAFE_TEXT:LINK": "リンク形式",
    "UNSAFE_TEXT:MARKUP": "タグ形式",
    "UNSAFE_TEXT:MENTION": "メンション形式",
    "UNSAFE_TEXT:DOMAIN": "ドメイン形式",
    "UNSAFE_TEXT:CONTROL": "制御文字",
    "UNSAFE_TEXT:NO_JAPANESE": "日本語表記なし",
}


def _reason(row):
    reason = row.get("reason")
    code = row.get("unsafe_text")
    if reason == "UNSAFE_TEXT" and code in UNSAFE_TEXT_CODES:
        return f"UNSAFE_TEXT:{code}"
    if not isinstance(reason, str) or ":" in reason:
        return "OTHER"
    return reason


def unsafe_counts(rows, checked):
    """Keep selection holds visible too. No raw text, identifiers or open-ended keys."""
    counts = {}
    for row in rows:
        if row.get("status") == "HELD" and row.get("reason") == "UNSAFE_TEXT":
            stage = counts.setdefault(_outcome(row, checked), {})
            code = _reason(row).partition(":")[2] or "UNKNOWN"
            stage[code] = stage.get(code, 0) + 1
    return counts


_VALIDATION_LABELS = {
    **_TEXT_LABELS,
    "NUMBER_MISMATCH": "数値・単位",
    "DATE_ROLE_MISMATCH": "日付の用途",
    "UNCHECKED_TEXT": "照合範囲",
    "BAD_REFERENCE": "参照番号",
    "REVISION_MISMATCH": "版の不一致",
    "EVIDENCE_REQUIRED": "出典",
    "MISSING_EVIDENCE_REF": "根拠番号なし",
    "HEADING_ONLY": "見出しだけでは根拠不足",
    "PREMISE_REQUIRED": "考察の前提",
    **{f"{field}:{category}": label for (field, category), label in _PREMISE_LABELS.items()},
    "INVALID_OUTPUT": "応答形式",
    "OTHER": "その他",
}


def validation_counts(rows, checked):
    """One primary reason per final machine hold. Never persist model text."""
    counts = {}
    for row in rows:
        if _outcome(row, checked) != "validation_hold":
            continue
        reason = _reason(row)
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
        if reason == "PREMISE_REQUIRED":
            pair = _premise_pair(row.get("premise_check"))
            if pair in _PREMISE_LABELS:
                reason = ":".join(pair)
        elif reason not in _VALIDATION_LABELS:
            reason = "OTHER"
        counts[reason] = counts.get(reason, 0) + 1
    return counts


_GENERATION_LABELS = {
    "INVALID_BASIS": "抽出した根拠を原文で確認できない",
    "DETAIL_NOT_DISTINCT": "詳細が要約以下の長さ・要約の繰り返し",
    "ARTICLE_OUTPUT_LIMIT": "生成の出力上限",
    "ARTICLE_JSON_INVALID": "JSON形式",
    "ARTICLE_FIELDS_INVALID": "原稿の項目",
    "ARTICLE_EMPTY": "本文なし",
    "INVALID_OUTPUT": "応答形式",
    "BUDGET_BLOCKED": "予算不足",
    "COST_OVERRUN": "予約額超過",
    "BILLING_BLOCKED": "支払い制限",
    "AUTH_BLOCKED": "認証エラー",
    "ROUTE_BLOCKED": "利用経路の停止",
    "TEMPORARY_FAILURE": "APIの一時障害",
    "OUTCOME_UNKNOWN": "APIの結果不明",
    "USAGE_UNKNOWN": "利用量不明",
    "MODEL_ABSTAINED": "根拠不足で作成見送り",
    "INPUT_TOO_LARGE": "入力上限",
    **_TEXT_LABELS,
    "COPY_REVIEW": "原文との長い一致",
    "HEADLINE_REVIEW": "見出しの形式",
    "OTHER": "その他",
}


_CHECK_ERROR_LABELS = {
    **_GENERATION_LABELS,
    "CHECK_OUTPUT_LIMIT": "照合の出力上限",
    "ALREADY_SETTLED": "精算済みで再送なし",
}


def generation_counts(rows, checked):
    return _hold_counts(rows, checked, "generation_hold", _GENERATION_LABELS)


def check_error_counts(rows, checked):
    return _hold_counts(rows, checked, "check_error", _CHECK_ERROR_LABELS)


def check_error_text(counts, total):
    return _reason_text(counts, total, _CHECK_ERROR_LABELS)


def _hold_counts(rows, checked, outcome, labels):
    counts = {}
    for row in rows:
        if _outcome(row, checked) != outcome:
            continue
        reason = _reason(row)
        if reason not in labels:
            reason = "OTHER"
        counts[reason] = counts.get(reason, 0) + 1
    return counts


def generation_text(counts, total):
    return _reason_text(counts, total, _GENERATION_LABELS)


def validation_text(counts, total):
    return _reason_text(counts, total, _VALIDATION_LABELS)


def _reason_text(counts, total, labels):
    """Reject partial, inconsistent or legacy records. Render only trusted labels."""
    if type(total) is not int or not isinstance(counts, dict):
        return None
    if (
        any(k not in labels or type(v) is not int or v <= 0 for k, v in counts.items())
        or sum(counts.values()) != total
    ):
        return None
    return (
        "、".join(f"{title} {counts[key]}件" for key, title in labels.items() if key in counts)
        or "なし"
    )
