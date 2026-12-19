"""Validate the independent reader's coverage and bind it to one draft."""

import re
from dataclasses import asdict, dataclass

from pjt03.common.config import digest, encoded
from pjt03.editorial.checks import NUMBER, Article, evidence_quantities, quantities, unmatched_facts
from pjt03.editorial.selection import TOPIC_HASH, TOPICS, Hold, Selection, exact, fold, index, plain


@dataclass(frozen=True)
class Claim:
    sentence: int
    field: str
    text: str
    kind: str
    evidence: tuple[int, ...]
    premise_ids: tuple[int, ...]
    verdict: str
    reason: str


@dataclass(frozen=True)
class Proof:
    reference: str
    source_id: str
    version: str
    claims: tuple[Claim, ...]

    def refs(self, *fields: str) -> tuple[int, ...]:
        numbers = set()
        for claim in self.claims:
            if claim.field in fields:
                numbers.update(claim.evidence)
                for i in claim.premise_ids:
                    numbers.update(self.claims[i].evidence)
        return tuple(sorted(numbers))


def selection_data(value: Selection) -> dict:
    return {k: v for k, v in vars(value).items() if k != "event"}


def reference(selection: Selection, draft: Article, grants: tuple[str, ...]) -> str:
    return reference_for_catalog(selection, draft, grants, TOPIC_HASH)


def reference_for_catalog(
    selection: Selection, draft: Article, grants: tuple[str, ...], catalog_hash: str
) -> str:
    """Reconstruct a digest. Live verification always calls reference with the current catalog."""
    event = selection.event
    sources = [
        (s.source.fingerprint, s.url, s.version, s.title, s.description_hash) for s in event.stories
    ]
    return digest(
        encoded(
            [
                event.event_id,
                sources,
                catalog_hash,
                selection_data(selection),
                asdict(draft),
                grants,
            ]
        )
    )


def criteria(selection: Selection) -> list[dict]:
    return [
        v
        for key, v in TOPICS.items()
        if key == selection.topic or (not selection.topic and selection.primary in v["lectures"])
    ] or [{"decision": "講義との具体的な接点と判断に必要な条件を説明できるか。"}]


def sentences(draft: Article) -> list[dict]:
    result = []
    fields = asdict(draft)
    for field in (
        "title",
        "summary",
        "detail",
        "significance",
        "example",
        "explanation",
        "focus",
        "discussion",
    ):
        if field not in fields:
            continue
        value = fields[field]
        for text in re.findall(r"[^。！？!?]*[。！？!?]+|[^。！？!?]+$", value):
            result.append(dict(sentence=len(result), field=field, text=text))
    return result


def _links(value, length: int) -> tuple[int, ...]:
    if type(value) is not list:
        raise Hold()
    values = tuple(index(i, length) for i in value)
    if len(values) != len(set(values)):
        raise Hold("BAD_REFERENCE")
    return values


class JudgeHold(Hold):
    """An explicit negative verdict, distinct from an incomplete response."""

    def __init__(self, reason, part, claim):
        super().__init__(reason)
        # Pass only validated positions and verdicts, never arbitrary judge prose.
        self.detail = dict(
            field=part["field"],
            sentence=part["sentence"],
            kind=claim["kind"],
            category=claim["verdict"],
        )


class NumberMismatch(Hold):
    """Trace the failed comparison without retaining any claim, amount or source text."""

    def __init__(self, part, kind, missing, basis, facts):
        super().__init__("NUMBER_MISMATCH")
        source = evidence_quantities("\n".join(facts))
        values = {value for value, _ in basis}
        if missing <= source:
            category = "OUTSIDE_PREMISES" if kind == "inference" else "OUTSIDE_EVIDENCE"
        elif all(value in values for value, _ in missing):
            category = "UNIT_DIFFERENCE"
        else:
            category = "VALUE_UNMATCHED"
        self.detail = dict(
            field=part["field"], sentence=part["sentence"], kind=kind, category=category
        )


def validated_claims(draft: Article, selection: Selection, grants: tuple[str, ...], reply: dict):
    """Validate the response in order. Exhaust it before counting any evaluation verdict."""
    d = exact(reply, "reference claims")
    expected = reference(selection, draft, grants)
    if expected != d["reference"]:
        raise Hold("REVISION_MISMATCH")
    parts = sentences(draft)
    lead = selection.event.lead
    if type(d["claims"]) is not list or not d["claims"]:
        raise Hold("UNCHECKED_TEXT")
    checked: list[Claim] = []
    pos = offset = 0
    for item in d["claims"]:
        c = exact(item, "sentence end kind evidence premise_ids verdict reason")
        if index(c["sentence"], len(parts)) != pos:
            raise Hold("UNCHECKED_TEXT")
        part = parts[pos]
        whole = part["text"]
        end = len(whole) if c["end"] is None else index(c["end"], len(whole) + 1)
        # A split inside an amount (including decimal and unit) could hide a mismatch.
        if end < len(whole):
            boundary = len(fold(whole[:end]))
            if any(m.start() < boundary < m.end() for m in NUMBER.finditer(fold(whole))):
                raise Hold("UNCHECKED_TEXT")
        text = whole[offset:end]
        if not text.strip() or (
            offset
            and whole[offset - 1].isascii()
            and whole[offset - 1].isalnum()
            and whole[offset].isascii()
            and whole[offset].isalnum()
        ):
            raise Hold("UNCHECKED_TEXT")
        refs = _links(c["evidence"], len(lead.facts))
        premises = _links(c["premise_ids"], len(checked))
        verdict = c["verdict"]
        if c["kind"] == "fact":
            if premises or verdict not in ("一致", "不足", "矛盾"):
                raise Hold()
            if verdict == "一致" and not refs:
                raise Hold("EVIDENCE_REQUIRED")
        elif c["kind"] == "inference":
            if (
                refs
                or part["field"] in ("title", "summary", "detail")
                or verdict not in ("妥当", "前提不足", "飛躍")
            ):
                raise Hold()
            if verdict == "妥当" and (
                not premises
                or any(checked[i].kind != "fact" for i in premises)
                or not any(checked[i].field == "summary" for i in premises)
            ):
                raise Hold("PREMISE_REQUIRED")
        else:
            raise Hold()
        claim = Claim(
            pos, part["field"], text, c["kind"], refs, premises, verdict, plain(c["reason"])
        )
        checked.append(claim)
        yield claim
        if end == len(whole):
            pos += 1
            offset = 0
        else:
            offset = end
    if pos != len(parts):
        raise Hold("UNCHECKED_TEXT")


_REJECTIONS = {
    "矛盾": "CONTRADICTION",
    "不足": "EVIDENCE_REQUIRED",
    "飛躍": "INVALID_INFERENCE",
    "前提不足": "PREMISE_REQUIRED",
}


def verify_claims(
    draft: Article, selection: Selection, grants: tuple[str, ...], reply: dict
) -> Proof:
    lead = selection.event.lead
    checked: list[Claim] = []
    # A negative cannot be credited or trigger a rewrite until the entire reply is valid.
    claims = tuple(validated_claims(draft, selection, grants, reply))
    for claim in claims:
        part = dict(field=claim.field, sentence=claim.sentence)
        if reason := _REJECTIONS.get(claim.verdict):
            raise JudgeHold(reason, part, dict(kind=claim.kind, verdict=claim.verdict))
        if claim.kind == "fact":
            basis = "\n".join(lead.facts[i] for i in claim.evidence)
            basis_values = evidence_quantities(basis)
        else:
            basis = "\n".join(checked[i].text for i in claim.premise_ids)
            basis_values = quantities(basis)
        if claim.kind == "fact" and claim.field in ("title", "summary", "detail"):
            missing = unmatched_facts(claim.text, basis)
        else:
            missing = quantities(claim.text, measured_only=True) - basis_values
        if missing:
            raise NumberMismatch(part, claim.kind, missing, basis_values, lead.facts)
        checked.append(claim)
    return Proof(reply["reference"], lead.source.source_id, lead.version, tuple(checked))
