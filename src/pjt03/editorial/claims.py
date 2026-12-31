"""Validate the independent reader's coverage and bind it to one draft."""

import re
from collections import Counter
from dataclasses import asdict, dataclass
from itertools import groupby, pairwise

from pjt03.common.config import digest, encoded
from pjt03.editorial.checks import (
    Article,
    SixArticle,
    conflicting_prices,
    evidence_quantities,
    quantities,
    same_numbers,
    unmatched_facts,
)
from pjt03.editorial.numeric_notation import interval_mismatches
from pjt03.editorial.selection import (
    LECTURE_HASH,
    TOPIC_HASH,
    TOPICS,
    Hold,
    LectureSelection,
    Selection,
    exact,
    fold,
    index,
    plain,
)
from pjt03.editorial.units import find, split_source, tag_sentences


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
    warnings = ()  # Keep the persisted shape of ordinary proofs unchanged.

    def refs(self, *fields: str) -> tuple[int, ...]:
        numbers = set()
        for claim in self.claims:
            if claim.field in fields:
                numbers.update(claim.evidence)
                for i in claim.premise_ids:
                    numbers.update(self.claims[i].evidence)
        return tuple(sorted(numbers))


@dataclass(frozen=True)
class WarnedProof(Proof):
    warnings: tuple[dict, ...]


def selection_data(value: Selection) -> dict:
    return {k: v for k, v in vars(value).items() if k != "event"}


def reference(selection: Selection, draft: Article, grants: tuple[str, ...]) -> str:
    catalog = LECTURE_HASH if isinstance(selection, LectureSelection) else TOPIC_HASH
    return reference_for_catalog(selection, draft, grants, catalog)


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


def sentences(draft: Article, *, include_discussion=False) -> list[dict]:
    """Only editing and pre-existing proofs need the discussion prompt as a sentence."""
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
        if field not in fields or (field == "discussion" and not include_discussion):
            continue
        value = fields[field]
        for text in re.findall(r"[^。！？!?]*[。！？!?]+|[^。！？!?]+$", value):
            result.append(dict(sentence=len(result), field=field, text=text))
    return result


class EvidenceGap(Hold):
    """A machine-rejected match, distinct from an explicit judge verdict."""

    def __init__(self, category, detail=None):
        super().__init__("EVIDENCE_REQUIRED")
        self.category = category
        self.detail = detail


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
    # possible when a stored row holds only part of a sentence.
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
        # A stored partial row must not turn "始まったわけではない" into a positive claim.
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
    lesson_trial=False,
    _sources=None,
) -> tuple[Claim, ...]:
    """Resolve every tag and check the whole reply before counting any evaluation verdict."""
    d = exact(reply, "reference claims")
    expected = reference(selection, draft, grants)
    if lesson_trial:
        from pjt03.editorial import mechanisms

        if entry := mechanisms.lookup(selection):
            expected = mechanisms.bind(expected, entry)
    if expected != d["reference"]:
        raise Hold("REVISION_MISMATCH")
    if type(d["claims"]) is not list:
        raise Hold("UNCHECKED_TEXT")
    lines = tag_sentences(sentences(draft))
    units = split_source(selection.event.lead.facts)
    answers = {line.tag: [] for line in lines}
    for item in d["claims"]:
        c = exact(item, "tag verdicts")
        if type(c["verdicts"]) is not list or not c["verdicts"]:
            raise Hold("UNCHECKED_TEXT")
        for v in c["verdicts"]:
            v = exact(v, "kind verdict evidence reason")
            if v["kind"] not in ("fact", "inference") or type(v["evidence"]) is not list:
                raise Hold()
            cited = [find(units if v["kind"] == "fact" else lines, tag) for tag in v["evidence"]]
            if None in cited or not find(lines, c["tag"]):
                raise Hold("BAD_REFERENCE")
            answers[c["tag"]].append((v, cited))
    rows = [(x, *a) for x in lines for a in sorted(answers[x.tag], key=lambda a: a[0]["kind"])]
    # Keep a sentence without facts as an invalid premise instead of dropping it.
    premises = {
        line: [i for i, (x, v, _) in enumerate(rows) if x == line and v["kind"] == "fact"]
        or [i for i, (x, _, _) in enumerate(rows) if x == line][:1]
        for line in lines
    }
    claims = []
    for line, v, cited in rows:
        fact = v["kind"] == "fact"
        if _sources is not None:
            _sources.append(tuple(cited) if fact else ())
        links = [x.fact for x in cited] if fact else [i for x in cited for i in premises[x]]
        links = tuple(dict.fromkeys(links))
        refs = (links, ()) if fact else ((), links)
        reason = plain(v["reason"], mask_symbols=True)
        claims.append(
            Claim(line.sentence, line.field, line.text, v["kind"], *refs, v["verdict"], reason)
        )
    return check_claims(draft, selection, tuple(claims))


def check_claims(draft: Article, selection: Selection, claims: tuple[Claim, ...]):
    """Check the stored form too. Archived rows can hold consecutive parts of one sentence."""
    lead = selection.event.lead
    # Only archived proofs can contain discussion rows. Preserve their original indices.
    archived = any(c.field == "discussion" for c in claims)
    parts = {p["sentence"]: p for p in sentences(draft, include_discussion=archived)}
    if any(a.sentence > b.sentence for a, b in pairwise(claims)):
        raise Hold("UNCHECKED_TEXT")
    groups = {n: list(rows) for n, rows in groupby(claims, key=lambda c: c.sentence)}
    if list(groups) != list(parts) or any(
        not part["text"].strip()
        or _joined(groups[n]) != part["text"]
        or any(c.field != part["field"] for c in groups[n])
        for n, part in parts.items()
    ):
        raise Hold("UNCHECKED_TEXT")
    for c in claims:
        for i in c.evidence:
            index(i, len(lead.facts))
        for i in c.premise_ids:
            index(i, len(claims))
        if c.kind == "fact":
            if c.premise_ids or c.verdict not in ("一致", "不足", "矛盾"):
                raise Hold()
            if c.verdict == "一致" and not c.evidence:
                raise EvidenceGap("MISSING_EVIDENCE_REF")
            # Matching verdicts on one sentence share their evidence, as in a single verdict.
            same = [x for x in groups[c.sentence] if x.kind == "fact" and x.text == c.text]
            same = same if all(x.verdict == "一致" for x in same) else [c]
            if (
                c.verdict == "一致"
                and selection.event.routes == ("cloud_notes",)
                and {i for x in same for i in x.evidence} == {len(lead.facts) - 1}
                and lead.facts[-1] == lead.title
                and not heading_supports(lead.title, c.text, sentence=parts[c.sentence]["text"])
            ):
                raise EvidenceGap("HEADING_ONLY")
        elif (
            c.kind != "inference"
            or c.evidence
            or c.field in ("title", "summary", "detail")
            or c.verdict not in ("妥当", "前提不足", "飛躍")
        ):
            raise Hold()
        elif c.verdict == "妥当" or (isinstance(draft, SixArticle) and c.verdict == "前提不足"):
            if c.verdict == "妥当" and not c.premise_ids:
                raise PremiseGap(c.field, "MISSING_PREMISE")
            if any(claims[i].kind != "fact" for i in c.premise_ids):
                raise PremiseGap(c.field, "INFERENCE_REFERENCE")
        if c.field == "related_note" and c.kind != "inference":
            raise PremiseGap(c.field, "NOTE_AS_FACT")
    return claims


_REJECTIONS = {
    "矛盾": "CONTRADICTION",
    "不足": "EVIDENCE_REQUIRED",
    "飛躍": "INVALID_INFERENCE",
    "前提不足": "PREMISE_REQUIRED",
}


def _joined(claims) -> str:
    """Two verdicts repeat the sentence. Archived parts follow one another."""
    return "".join(dict.fromkeys(c.text for c in claims))


def _missing_numbers(claim, text, basis, values, lead):
    if claim.kind == "fact" and claim.field in ("title", "summary", "detail"):
        missing = unmatched_facts(text, basis)
    else:
        missing = quantities(text, measured_only=True) - values
        missing |= conflicting_prices(text, basis)
        missing |= interval_mismatches(fold(text), fold(basis))
    return same_numbers(missing, text, basis, lead) if claim.kind == "fact" else missing


def _checks(lead, claims, six, sources=None):
    """Call only after validating all sentences, evidence indices and premises."""
    for i, claim in enumerate(claims):
        part = dict(field=claim.field, sentence=claim.sentence)
        if reason := _REJECTIONS.get(claim.verdict):
            yield i, JudgeHold(reason, part, dict(kind=claim.kind, verdict=claim.verdict)), set()
            if not six or claim.verdict not in ("不足", "前提不足"):
                continue
            # A reviewable shortage must still pass its independent numeric checks.
        # One sentence is one numeric statement: its facts must support every number in it.
        facts = [c for c in claims if c.sentence == claim.sentence and c.kind == "fact"]
        if claim.kind == "fact":
            if any(c.verdict in _REJECTIONS for c in facts):
                if not six:
                    continue
                # Never borrow evidence from another verdict to clear a shortage.
                facts = [claim]
            if claim is not facts[0]:
                continue
            text = _joined(facts)
            cited = dict.fromkeys(n for c in facts for n in c.evidence)
            basis = "\n".join(lead.facts[n] for n in cited)
            basis_values = evidence_quantities(basis)
        else:
            if any(c.text == claim.text for c in facts):
                continue
            text = claim.text
            cited = [claims[i] for i in sorted(claim.premise_ids)]
            basis = "\n".join(_joined(rows) for _, rows in groupby(cited, lambda c: c.sentence))
            basis_values = quantities(basis)
        missing = _missing_numbers(claim, text, basis, basis_values, lead)
        if sources is not None and claim.kind == "fact":
            # Keep paragraph-level role conflicts, but don't let an uncited sentence
            # in the same paragraph supply a number the cited text never mentions.
            units = dict.fromkeys(u for j, c in enumerate(claims) if c in facts for u in sources[j])
            excerpt = "\n".join(u.text for u in units)
            if excerpt != basis:
                values = evidence_quantities(excerpt)
                extra = _missing_numbers(claim, text, excerpt, values, lead) - missing
                basis_values -= extra - values
                missing |= extra
        for unit in ("日付", "ドル", "米ドル", "円", "ユーロ"):
            roles = {pair for pair in missing & basis_values if pair[1] == unit}
            if roles:
                yield i, NumberMismatch(part, claim.kind, roles, basis_values, lead.facts), roles
                missing -= roles
        if missing:
            issue = NumberMismatch(part, claim.kind, missing, basis_values, lead.facts)
            if claim.kind == "fact" and not missing & basis_values:
                # Use the same notation rules for alternative references as for citations.
                # This changes the diagnostic only. Uncited quantities still require review.
                tags, remaining = [], missing.copy()
                for unit in split_source(lead.facts):
                    direct = evidence_quantities(unit.text) & missing
                    matches = direct | (missing - same_numbers(missing, text, unit.text, lead))
                    if matches:
                        tags.append(unit.tag)
                        remaining -= matches
                if not remaining or issue.detail["category"] == "OUTSIDE_EVIDENCE":
                    detail = dict(issue.detail, category="OUTSIDE_EVIDENCE")
                    issue = EvidenceGap(":".join(("OUTSIDE_EVIDENCE", *tags)), detail)
            yield i, issue, missing


def _issues(lead, claims):
    for i, issue, _ in _checks(lead, claims, False):
        yield claims[i], issue


def _evaluate(draft, selection, grants, reply, lesson_trial):
    sources = []
    claims = validated_claims(
        draft, selection, grants, reply, lesson_trial=lesson_trial, _sources=sources
    )
    lead = selection.event.lead
    if not isinstance(draft, SixArticle):
        return claims, (), list(_issues(lead, claims))
    from pjt03.editorial.warnings import warning

    warnings, holds = [], []
    for i, issue, missing in _checks(lead, claims, True, sources):
        review = warning(i, issue, missing, claims, sources)
        if review:
            warnings.append(review)
        else:
            holds.append((claims[i], issue))
    return claims, tuple(warnings), holds


def findings(draft, selection, grants, reply, *, anchors=False, lesson_trial=False):
    """Private diagnostic data. Never put free text into feedback or durable metrics."""
    claims, _, holds = _evaluate(draft, selection, grants, reply, lesson_trial)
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
        for claim, issue in holds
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


def recheck_claims(draft: Article, selection: Selection, claims: tuple[Claim, ...]) -> None:
    """Apply today's checks to stored rows, in the current form or split by position."""
    for _, issue in _issues(selection.event.lead, check_claims(draft, selection, claims)):
        raise issue


def verify_claims(
    draft: Article,
    selection: Selection,
    grants: tuple[str, ...],
    reply: dict,
    *,
    lesson_trial=False,
) -> Proof:
    # A negative cannot be credited or trigger a rewrite until the entire reply is valid.
    claims, warnings, holds = _evaluate(draft, selection, grants, reply, lesson_trial)
    if holds:
        raise holds[0][1]
    lead = selection.event.lead
    if warnings:
        return WarnedProof(
            reply["reference"], lead.source.source_id, lead.version, claims, warnings
        )
    return Proof(reply["reference"], lead.source.source_id, lead.version, claims)
