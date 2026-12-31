"""Pure text helpers for correction targeting, proposal validation, and sentence application."""

import re
import unicodedata
from dataclasses import asdict, replace

from pjt03.common.config import Hold, digest, encoded
from pjt03.editorial.claims import sentences
from pjt03.editorial.selection import plain

MAX_TARGETS = 32

_FIELD_LABELS: dict[str, str] = {
    "title": "見出し",
    "summary": "要約",
    "detail": "詳しい内容",
    "significance": "注目する理由と注意点",
    "example": "活用例（架空）",
    "explanation": "解説",
    "focus": "着眼点",
    "discussion": "議論の問い",
    "related_note": "関連講義の視点",
}
_LABEL_TO_FIELD: dict[str, str] = {
    unicodedata.normalize("NFKC", label): field for field, label in _FIELD_LABELS.items()
}
_LABEL_TO_FIELD.update(
    {"講義とのつながり": "explanation", "着目ポイント": "focus", "考える問い": "discussion"}
)
_LABEL_ALTERNATION = "|".join(
    re.escape(label) for label in sorted(_LABEL_TO_FIELD, key=len, reverse=True)
)

_SENTENCE_NUM_RE = re.compile(r"(?:第(\d+)文|(\d+)文目)")
_SENTENCE_NUM_NC = r"(?:第\d+文|\d+文目)"
_TARGET_GROUP_RE = re.compile(
    rf"({_LABEL_ALTERNATION})"
    rf"(?:の|[\s:・/(「]*)"
    rf"({_SENTENCE_NUM_NC}(?:\s*(?:と|および|、|,|・|/)\s*{_SENTENCE_NUM_NC})*)"
)
_DANGLING_LABEL_RE = re.compile(
    rf"(?<![ぁ-んァ-ヶ一-龯A-Za-z0-9])({_LABEL_ALTERNATION})(?=[をもはのや、。]|と(?!して)|$)"
)


def _parse_instruction_targets(instruction: str) -> set[tuple[str, int]]:
    norm = unicodedata.normalize("NFKC", instruction)
    # A bare mention is unsafe when the instruction excludes one of its targets.
    if re.search(
        r"(?<!必)ず|ない|なく|なかっ|ぬ|ません|以外|除[くきい外]|そのまま|維持|不要|禁止|残[しす]|見送|触れ|るな|据え置|据置|保持|変更なし",
        norm,
    ):
        raise Hold("TARGET_AMBIGUOUS")
    matched: set[tuple[str, int]] = set()
    covered_spans: list[tuple[int, int]] = []

    for match in _TARGET_GROUP_RE.finditer(norm):
        field = _LABEL_TO_FIELD[match.group(1)]
        if covered_spans:
            # Distinct clauses can give opposite instructions. Only a list of
            # explicit targets sharing one instruction is safe to interpret.
            between = norm[covered_spans[-1][1] : match.start()].strip()
            if between not in ("と", "および", "、", ",", "・", "/"):
                raise Hold("TARGET_AMBIGUOUS")
        covered_spans.append(match.span())
        for num_match in _SENTENCE_NUM_RE.finditer(match.group(2)):
            pos = int(num_match.group(1) or num_match.group(2))
            if pos < 1:
                raise Hold("TARGET_AMBIGUOUS")
            matched.add((field, pos))

    for num_match in _SENTENCE_NUM_RE.finditer(norm):
        start, end = num_match.span()
        if not any(s <= start and end <= e for s, e in covered_spans):
            raise Hold("TARGET_AMBIGUOUS")

    if covered_spans:
        chars = list(norm)
        for start, end in covered_spans:
            for idx in range(start, end):
                chars[idx] = " "
        masked = "".join(chars)
    else:
        masked = norm

    if _DANGLING_LABEL_RE.search(masked):
        raise Hold("TARGET_AMBIGUOUS")

    if not matched or (len(matched) > 1 and re.search("だけ|のみ", norm)):
        raise Hold("TARGET_AMBIGUOUS")

    return matched


def _chunks(draft):
    parts = {}
    for segment in sentences(draft, include_discussion=True):
        parts.setdefault(segment["field"], []).append(segment["text"])
    return parts


def targets(draft, findings):
    parts = _chunks(draft)
    result = {}
    for finding in findings:
        if finding["field"] == "discussion":
            continue
        field, pos = finding["field"], finding["position"]
        if field not in parts or not 1 <= pos <= len(parts[field]):
            raise Hold("VALIDATION_FAILED")
        # Reasons have already been screened when the hold was saved.
        target = result.setdefault(
            (field, pos),
            dict(
                field=field,
                position=pos,
                before=parts[field][pos - 1],
                category=finding["category"],
                reason="",
            ),
        )
        if not target["reason"]:
            target["reason"] = finding["reason"]
    if not 1 <= len(result) <= MAX_TARGETS:
        raise Hold("VALIDATION_FAILED")
    return list(result.values())


def _key(item):
    return item["field"], item["position"]


def proposals(targets, reply, set_id, fact_count):
    if type(reply) is not dict or reply.keys() != {"changes"}:
        raise Hold("VALIDATION_FAILED")
    changes = reply["changes"]
    remaining = {_key(t): t for t in targets}
    if (
        type(changes) is not list
        or not 1 <= len(changes) == len(remaining) == len(targets) <= MAX_TARGETS
    ):
        raise Hold("VALIDATION_FAILED")
    result = {}
    for change in changes:
        if (
            type(change) is not dict
            or change.keys() != {"field", "position", "after", "fact_indices"}
            or type(change["field"]) is not str
            or type(change["position"]) is not int
        ):
            raise Hold("VALIDATION_FAILED")
        key = _key(change)
        target = remaining.pop(key, None)
        indices = change["fact_indices"]
        if (
            not target
            or type(indices) is not list
            or any(type(i) is not int or not 0 <= i < fact_count for i in indices)
            or len(set(indices)) != len(indices)
        ):
            raise Hold("VALIDATION_FAILED")
        after = plain(change["after"], jp=False)
        if after == target["before"].strip():
            raise Hold("UNCHANGED")
        result[key] = dict(
            target, after=after, fact_indices=indices, proposal_id=digest(encoded([set_id, change]))
        )
    return [result[_key(t)] for t in targets]


def selected(items, decisions, instruction):
    # The request handler already enforces one explicit decision per proposal.
    ids = {d["proposal_id"] for d in decisions if d["decision"] == "accept"}
    if ids or not instruction:
        return [item for item in items if item["proposal_id"] in ids]
    matched = _parse_instruction_targets(instruction)
    if not matched.issubset({_key(item) for item in items}):
        raise Hold("TARGET_AMBIGUOUS")
    return [
        {k: v for k, v in item.items() if k != "after"} for item in items if _key(item) in matched
    ]


def apply_changes(draft, items):
    parts = _chunks(draft)
    changed = set()
    for item in items:
        field, pos = _key(item)
        if (
            field == "discussion"
            or field not in parts
            or not 1 <= pos <= len(parts[field])
            or (field, pos) in changed
            or parts[field][pos - 1] != item["before"]
        ):
            raise Hold("VALIDATION_FAILED")
        changed.add((field, pos))
        parts[field][pos - 1] = item["after"]
    updated = replace(draft, **{name: "".join(chunks) for name, chunks in parts.items()})
    # Reject sentence merges, splits or boundary shifts, including into a skipped sentence.
    if _chunks(updated) != parts:
        raise Hold("VALIDATION_FAILED")
    return asdict(updated)
