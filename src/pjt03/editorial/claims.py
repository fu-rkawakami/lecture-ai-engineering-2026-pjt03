"""Validate the independent reader's coverage and bind it to one draft."""

import re
from collections import Counter
from dataclasses import asdict, dataclass, replace
from itertools import groupby

from pjt03.common.config import digest, encoded
from pjt03.editorial.calendar_dates import DATE
from pjt03.editorial.checks import (
    NUMBER,
    Article,
    _ungroup,
    conflicting_prices,
    evidence_quantities,
    quantities,
    unmatched_facts,
)
from pjt03.editorial.numeric_notation import INTERVAL_SPAN, SIGNED_AMOUNT, interval_mismatches
from pjt03.editorial.selection import TOPIC_HASH, TOPICS, Hold, Selection, exact, fold, index, plain
from pjt03.editorial.token_rates import (
    complete_rate,
    local_price,
    token_price,
    unsupported_word_amount,
)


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


def perspectives(number: int) -> dict[str, str]:
    return {key: v["decision"] for key, v in TOPICS.items() if number in v["lectures"]}


def criteria(selection: Selection, draft: Article | None = None) -> list[dict]:
    primary = [
        v
        for key, v in TOPICS.items()
        if key == selection.topic or (not selection.topic and selection.primary in v["lectures"])
    ] or [{"decision": "講義との具体的な接点と判断に必要な条件を説明できるか。"}]
    if hasattr(draft, "related_note"):
        if len(selection.related) != 1:
            raise Hold("INVALID_LECTURE")
        primary.append({"related_note": perspectives(selection.related[0])})
    return primary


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
        "related_note",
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


class EvidenceGap(Hold):
    """A machine-rejected match, distinct from an explicit judge verdict."""

    def __init__(self, category):
        super().__init__("EVIDENCE_REQUIRED")
        self.category = category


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


class PremiseGap(Hold):
    """Structural defect, never a semantic verdict or a repair instruction."""

    def __init__(self, field, category):
        super().__init__("PREMISE_REQUIRED")
        self.detail = dict(field=field, category=category)


def premise_diagnostic(issue):
    if isinstance(issue, PremiseGap):
        return issue.detail
    if isinstance(issue, JudgeHold) and issue.reason == "PREMISE_REQUIRED":
        return dict(field=issue.detail["field"], category="JUDGE_PREMISE")
    return None


class NumberMismatch(Hold):
    """Trace the failed comparison without retaining any claim, amount or source text."""

    def __init__(self, part, kind, missing, basis, facts):
        super().__init__("NUMBER_MISMATCH")
        source = evidence_quantities("\n".join(facts))
        values = {value for value, _ in basis}
        if any(unit == "日付" for _, unit in missing & basis):
            category = "DATE_ROLE_MISMATCH"
        elif any(unit in ("ドル", "米ドル", "円", "ユーロ") for _, unit in missing & basis):
            category = "PRICE_ROLE_MISMATCH"
        elif any(unit == "無効日付" for _, unit in missing):
            category = "INCOMPLETE_OR_INVALID_DATE"
        elif missing <= source:
            category = "OUTSIDE_PREMISES" if kind == "inference" else "OUTSIDE_EVIDENCE"
        elif all(value in values for value, _ in missing):
            category = "UNIT_DIFFERENCE"
        else:
            category = "VALUE_UNMATCHED"
        self.detail = dict(
            field=part["field"], sentence=part["sentence"], kind=kind, category=category
        )


def _stage_statement(name: str, availability: tuple[str, ...], text: str) -> bool:
    """Match a complete predicate, preserving the product's service and release stage."""
    product, _, service = name.partition(" in ")
    if not product:
        return False
    subject = re.escape(product)
    if service:
        subject = rf"{re.escape(service)}(?:で|上で|にて){subject}"

    # Do not strip verbs or qualifiers from the claim. A bare predicate is also
    # possible when the judge splits the subject into a separate claim.
    if "一般提供" in availability:
        launch = "一般提供"
    else:
        preview = "プレビュー"
        if "公開プレビュー" in availability:
            preview = r"(?:公開|パブリック)?プレビュー"
        launch = rf"{preview}提供"
        if re.fullmatch(
            rf"(?:(?:{subject}[がは])?{preview}(?:段階にあ(?:る|ります)|版?で利用可能にな(?:った|りました))"
            rf"|(?:{subject}を)?{preview}版?として提供してい(?:る|ます))。?",
            text,
        ):
            return True
    return bool(re.fullmatch(rf"(?:{subject}の)?{launch}が始ま(?:った|りました)。?", text))


def heading_supports(title: str, text: str, *, sentence: str | None = None) -> bool:
    """A section label alone supports its product and stage, never terms of use."""
    name, _, stage = fold(title).rpartition(" (")
    if stage not in ("ga)", "general availability)", "preview)", "public preview)"):
        return False
    availability = (
        ("一般提供", "ga", "general availability")
        if "preview" not in stage
        else (
            "プレビュー",
            "preview",
        )
    )
    if stage == "public preview)":
        availability += ("公開プレビュー", "パブリックプレビュー", "public preview")
    if not name.strip():
        return False
    # Do not allow arbitrary Japanese suffixes (prices, defaults, dates, audiences).
    labels = sorted((*name.split(" in "), *availability), key=len, reverse=True)
    value = fold(text).strip()
    # A claim can end at the particle before a separately evidenced clause.
    # Keep the suffix out of the general grammar so it cannot qualify other facts.
    stage_fact = re.fullmatch(
        r"(一般提供|プレビュー|公開プレビュー|パブリックプレビュー)である点[をやもに、。]?", value
    )
    if stage_fact:
        return stage_fact[1] in availability
    if _stage_statement(name, availability, value):
        # A split must not turn "始まったわけではない" into a positive claim.
        return (
            sentence is None
            or sentence == text
            or _stage_statement(name, availability, fold(sentence).strip())
        )
    if not any(label in value for label in labels):
        return False
    for label in labels:
        value = value.replace(label, " ")
    return not re.sub(
        r"[\s。、,:・「」『』()！？.!?]+|提供|開始|対応|され|した|する|です|ます|として|から|での|には|への|に|を|へ|で|が|の|は|と|中|版|だ|た|し|in",
        "",
        value,
    )


def validated_claims(
    draft: Article,
    selection: Selection,
    grants: tuple[str, ...],
    reply: dict,
    *,
    detail_premises=False,
    lesson_trial=False,
):
    """Validate the response in order. Exhaust it before counting any evaluation verdict."""
    d = exact(reply, "reference claims")
    expected = reference(selection, draft, grants)
    if lesson_trial:
        from pjt03.editorial import mechanisms

        if entry := mechanisms.lookup(selection):
            expected = mechanisms.bind(expected, entry)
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
            # In a fully parsed price sentence allow a split only at a clause
            # separator. Check the whole quote against the same evidence below.
            normalized = fold(whole)
            if (
                token_price(normalized)
                or unsupported_word_amount(normalized)
                or local_price(normalized)
            ) and not (end and whole[end - 1] == "、" and complete_rate(_ungroup(normalized))):
                raise Hold("UNCHECKED_TEXT")
            boundary = len(fold(whole[:end]))
            if any(
                m.start() < boundary < m.end()
                for pattern in (DATE, NUMBER, SIGNED_AMOUNT, INTERVAL_SPAN)
                for m in pattern.finditer(fold(whole))
            ):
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
        if offset and token_price(fold(whole)):
            prev = checked[-1]
            if (
                c["kind"] != "fact"
                or prev.kind != "fact"
                or (c["verdict"] == prev.verdict == "一致" and refs != prev.evidence)
            ):
                raise Hold("UNCHECKED_TEXT")
        verdict = c["verdict"]
        if c["kind"] == "fact":
            if premises or verdict not in ("一致", "不足", "矛盾"):
                raise Hold()
            if verdict == "一致" and not refs:
                raise EvidenceGap("MISSING_EVIDENCE_REF")
            if (
                verdict == "一致"
                and selection.event.routes == ("cloud_notes",)
                and refs == (len(lead.facts) - 1,)
                and lead.facts[-1] == lead.title
                and not heading_supports(lead.title, text, sentence=whole)
            ):
                raise EvidenceGap("HEADING_ONLY")
        elif c["kind"] == "inference":
            if (
                refs
                or part["field"] in ("title", "summary", "detail")
                or verdict not in ("妥当", "前提不足", "飛躍")
            ):
                raise Hold()
            if verdict == "妥当":
                if not premises:
                    raise PremiseGap(part["field"], "MISSING_PREMISE")
                if any(checked[i].kind != "fact" for i in premises):
                    raise PremiseGap(part["field"], "INFERENCE_REFERENCE")
                # Only an evidenced fact in the article body can anchor an inference.
                # The complete response still goes through _issues, including every premise.
                anchors = ("summary", "detail") if detail_premises else ("summary",)
                if not any(checked[i].field in anchors for i in premises):
                    code = "NO_BODY_REFERENCE" if detail_premises else "NO_SUMMARY_REFERENCE"
                    raise PremiseGap(part["field"], code)
        else:
            raise Hold()
        if part["field"] == "related_note" and c["kind"] != "inference":
            raise PremiseGap(part["field"], "NOTE_AS_FACT")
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


def _numeric_statements(claims):
    """Keep original claim text for verdicts, findings and premise indices."""
    for _, rows in groupby(claims, key=lambda c: c.sentence):
        group = list(rows)
        text = "".join(c.text for c in group)
        if len(group) == 1 or not token_price(fold(text)):
            for c in group:
                yield c, c.text
            continue
        # A rejected part makes the sentence ineligible for joint matching.
        # Keep the judge's reasons attached only to the rejected parts.
        rejected = [c for c in group if c.verdict in _REJECTIONS]
        if rejected:
            for c in rejected:
                yield c, c.text
        else:
            yield replace(group[0], text=text), text


def _premise_text(claims, indices):
    """Restore a split token rate only when every part was explicitly cited."""
    selected = set(indices)
    for _, items in groupby(enumerate(claims), key=lambda pair: pair[1].sentence):
        group = list(items)
        cited = [c.text for i, c in group if i in selected]
        if len(cited) > 1 and len(cited) == len(group) and token_price(fold("".join(cited))):
            yield "".join(cited)
        else:
            yield from cited


def _issues(lead, claims):
    """Call only after validating all spans, evidence indices and premises."""
    for claim, text in _numeric_statements(claims):
        part = dict(field=claim.field, sentence=claim.sentence)
        if reason := _REJECTIONS.get(claim.verdict):
            yield claim, JudgeHold(reason, part, dict(kind=claim.kind, verdict=claim.verdict))
            continue
        if claim.kind == "fact":
            basis = "\n".join(lead.facts[i] for i in claim.evidence)
            basis_values = evidence_quantities(basis)
        else:
            basis = "\n".join(_premise_text(claims, claim.premise_ids))
            basis_values = quantities(basis)
        if claim.kind == "fact" and claim.field in ("title", "summary", "detail"):
            missing = unmatched_facts(text, basis)
        else:
            missing = quantities(text, measured_only=True) - basis_values
            missing |= conflicting_prices(text, basis)
            missing |= interval_mismatches(fold(text), fold(basis))
        for unit in ("日付", "ドル", "米ドル", "円", "ユーロ"):
            roles = {pair for pair in missing & basis_values if pair[1] == unit}
            if roles:
                yield claim, NumberMismatch(part, claim.kind, roles, basis_values, lead.facts)
                missing -= roles
        if missing:
            yield claim, NumberMismatch(part, claim.kind, missing, basis_values, lead.facts)


def findings(
    draft, selection, grants, reply, *, anchors=False, detail_premises=False, lesson_trial=False
):
    """Private diagnostic data. Never put free text into feedback or durable metrics."""
    claims = tuple(
        validated_claims(
            draft,
            selection,
            grants,
            reply,
            detail_premises=detail_premises,
            lesson_trial=lesson_trial,
        )
    )
    first = {}
    for claim in claims:
        first.setdefault(claim.field, claim.sentence)
    return [
        dict(
            field=claim.field,
            position=claim.sentence - first[claim.field] + 1,
            category=issue.detail["category"],
            kind=claim.kind,
            reason=claim.reason if isinstance(issue, JudgeHold) else "",
            **({"anchor": digest(fold(claim.text).strip().encode())} if anchors else {}),
        )
        for claim, issue in _issues(selection.event.lead, claims)
    ]


def compare_findings(before, after):
    """Compare validated groups with multiplicity, not semantic identity of claims."""

    def counts(items):
        return Counter((x["field"], x["kind"], x["category"], x.get("anchor")) for x in items)

    initial, final = counts(before), counts(after)
    return dict(
        resolved=(initial - final).total(),
        persisting=(initial & final).total(),
        added=(final - initial).total(),
    )


def verify_claims(
    draft: Article,
    selection: Selection,
    grants: tuple[str, ...],
    reply: dict,
    *,
    detail_premises=False,
    lesson_trial=False,
) -> Proof:
    lead = selection.event.lead
    # A negative cannot be credited or trigger a rewrite until the entire reply is valid.
    claims = tuple(
        validated_claims(
            draft,
            selection,
            grants,
            reply,
            detail_premises=detail_premises,
            lesson_trial=lesson_trial,
        )
    )
    for _, issue in _issues(lead, claims):
        raise issue
    return Proof(reply["reference"], lead.source.source_id, lead.version, claims)
