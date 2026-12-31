"""Bind operator-only warnings to the existing proof. Never store a second article."""

import re
from decimal import Decimal
from functools import cache

from pjt03.common.config import Hold, digest, encoded
from pjt03.editorial.calendar_dates import DATE, separate_dates, year_months
from pjt03.editorial.checks import _COUNT_WORDS, NUMBER
from pjt03.editorial.selection import fold
from pjt03.editorial.units import split_source
from pjt03.editorial.warnings import number_spans

_MACHINE_REASONS = {
    "DATE_ROLE_MISMATCH": "日付が何を示すか、引用や前提と対応を確認してください。",
    "PRICE_ROLE_MISMATCH": "料金の対象や条件が金額と対応するか確認してください。",
    "INCOMPLETE_OR_INVALID_DATE": "日付が不完全か、暦にない日付です。",
    "OUTSIDE_EVIDENCE": "資料中の数値を引用した根拠で確認できません。",
    "OUTSIDE_PREMISES": "資料中の数値を考察の前提で確認できません。",
    "UNIT_DIFFERENCE": "数値の単位が異なるか、根拠に同じ単位がありません。",
    "VALUE_UNMATCHED": "数値や範囲を引用または前提で確認できません。",
    "COUNT_UNIT": "件数の単位を確認してください。",
    "BARE_NUMBER": "数値の根拠を確認してください。",
}


def set_proof(evidence, proof=None):
    evidence.pop("warning_refs", None)
    if proof is None:
        evidence.update(claims=[], reference="")
        return
    evidence.update(claims=proof["claims"], reference=proof["reference"])
    if proof.get("warnings"):
        evidence["warning_refs"] = proof["warnings"]


def _ids(row):
    # proof_binding already binds article, grant, claims, facts and warning references.
    return [
        digest(encoded([row["sk"], row["revision"], row["proof_binding"], i]))
        for i, _ in enumerate(row["evidence"].get("warning_refs", ()))
    ]


def require_reviews(row, reviews):
    expected = _ids(row)
    if not expected and reviews is None:
        return
    if (
        type(reviews) is not list
        or len(reviews) != len(expected)
        or any(
            type(review) is not dict
            or review.keys() != {"id", "decision"}
            or type(review["id"]) is not str
            or review["decision"] != "ok"
            for review in reviews
        )
        or {review["id"] for review in reviews} != set(expected)
    ):
        raise Hold("REVIEW_REQUIRED")


_SCALE = re.compile(r"\s*(?:[十百千]?[万億兆]|[十百千]|million\b)", re.I)
_POWERS = {"十": 1, "百": 2, "千": 3, "万": 4, "億": 8, "兆": 12, "million": 6}
_WORDS = {word: i for i, word in enumerate(_COUNT_WORDS)} | {"single": 1, "million": 1000000}
_WORD = re.compile(rf"\b(?:{'|'.join(_WORDS)})\b", re.I | re.ASCII)
_VALUE = re.compile(r"[+-]?\d+(?:,\d{3})*(?:\.\d+)?")
_COUNTER = re.compile(r"\s*(?:個|種類|台|基|つ|本|回|段階|社)")


def _highlights(text, spans):
    """Extend only the view. A saved offset can end before the scale in 200万トークン."""
    result = []
    for start, end in spans:
        if text[end - 1].isdigit() or text[start:end].lower() in _WORDS:
            if scale := _SCALE.match(text, end):
                end = scale.end()
            # Use the same unit grammar after a scale or the upper end of a range.
            suffix = NUMBER.match("1" + text[end:].lower())
            if suffix["amount"] == "1" and suffix["unit"]:
                end += suffix.end() - 1
            elif counter := _COUNTER.match(text, end):
                end = counter.end()
        result.append(text[start:end])
    return result


def _values(token):
    """Display candidates only. Keep dates atomic and compare scaled amounts exactly."""
    text = fold(token)
    if DATE.fullmatch(text):
        return separate_dates(text)[1] | year_months(text)
    values = set()
    for m in _VALUE.finditer(text):
        scale = _SCALE.match(text, m.end())
        unit = scale[0].strip() if scale else ""
        power = _POWERS[unit] if unit == "million" else sum(_POWERS[c] for c in unit)
        values.add(Decimal(m[0].replace(",", "") + "e" + str(power)))
    if word := _WORD.match(text):
        values.add(
            _WORDS[word[0]] * (1000000 if text[word.end() :].strip().startswith("million") else 1)
        )
    return values


def _candidates(text):
    spans = number_spans(text) + [list(m.span()) for m in _WORD.finditer(text)]
    end = 0
    for start, stop in sorted(spans):
        if start >= end:
            (token,) = _highlights(text, [(start, stop)])
            end = start + len(token)
            yield token, _values(token)


def attach(row, view):
    evidence = row["evidence"]
    if row["state"] != "READY" or not evidence.get("warning_refs"):
        return
    sources = {
        unit.tag: dict(tag=unit.tag, fact=unit.fact, text=unit.text.strip())
        for unit in split_source(evidence["facts"])
    }

    @cache
    def candidates(tag):
        return list(_candidates(sources[tag]["text"]))

    def source(tag, wanted):
        row = sources[tag]
        matches = [t for t, values in candidates(tag) if values & wanted] if wanted else []
        return dict(row, highlights=matches) if matches else row

    warnings = []
    for key, ref in zip(_ids(row), evidence["warning_refs"], strict=True):
        claim = evidence["claims"][ref["claim"]]
        text = claim["text"]
        machine = _MACHINE_REASONS.get(ref.get("category", ref["code"]))
        spans = ref["spans"]
        if not spans and ref.get("category"):
            spans = number_spans(text)
        highlights = _highlights(text, spans)
        wanted = set().union(*map(_values, highlights)) if machine else set()
        warnings.append(
            dict(
                id=key,
                code=ref["code"],
                field=claim["field"],
                sentence=claim["sentence"],
                text=text,
                verdict=claim["verdict"],
                reason=claim["reason"],
                **({"machine_reason": machine} if machine else {}),
                highlights=highlights or [text],
                citations=[source(tag, wanted) for tag in ref["citations"]],
                references=[source(tag, wanted) for tag in ref["references"]],
            )
        )
    view["warnings"] = warnings
