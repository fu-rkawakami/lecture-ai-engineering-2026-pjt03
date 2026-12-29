"""Offline development helper for Issue #40 (K03/K04/K05 concept explanation trials).

Reuses pinned entries from config/mechanisms.json, keeps the existing fixture_url
restriction, and never performs network calls, AWS access, or production writes.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from pjt03.common.config import Hold, digest, encoded, fixture_url
from pjt03.editorial import claims, mechanisms
from pjt03.editorial.checks import Article, generated_article
from pjt03.editorial.selection import RELATIONS, Selection

PIN_POLICY_VERSION = "concept-pin-v3"
TRIAL_POLICY_VERSION = "concept-trial-v3"
K03_CONCEPT: tuple[str, int] = ("K03", 3)
K04_CONCEPT: tuple[str, int] = ("K04", 4)
K05_CONCEPT: tuple[str, int] = ("K05", 5)
ALLOWED_CONCEPTS: frozenset[tuple[str, int]] = frozenset({K03_CONCEPT, K04_CONCEPT, K05_CONCEPT})
DECISION_STATUSES: frozenset[str] = frozenset(
    {"APPLICABLE", "NOT_APPLICABLE", "UNCONFIRMED", "OUT_OF_SCOPE"}
)
NOT_APPLICABLE_BY_CONCEPT: dict[tuple[str, int], frozenset[str]] = {
    K03_CONCEPT: frozenset({"RATE_LIMIT_ONLY", "OTHER_VIEWPOINT_ONLY"}),
    K04_CONCEPT: frozenset({"SCORE_UPDATE_ONLY", "OTHER_VIEWPOINT_ONLY"}),
    K05_CONCEPT: frozenset(
        {
            "OTHER_VIEWPOINT_ONLY",
            "RERANK_ONLY",
            "QUALITY_CLAIM_ONLY",
            "PRE_SEARCH_FILTER_ONLY",
            "WITH_BACKFILL",
        }
    ),
}
UNCONFIRMED_BY_CONCEPT: dict[tuple[str, int], frozenset[str]] = {
    K03_CONCEPT: frozenset({"INSUFFICIENT_FACTS", "AMBIGUOUS"}),
    K04_CONCEPT: frozenset({"INSUFFICIENT_FACTS", "AMBIGUOUS"}),
    K05_CONCEPT: frozenset({"INSUFFICIENT_FACTS", "AMBIGUOUS", "EXCLUSION_CONDITION_UNKNOWN"}),
}
OUT_OF_SCOPE_REASONS: frozenset[str] = frozenset({"NO_TOPIC", "UNSUPPORTED_CONCEPT"})
NOT_APPLICABLE_REASONS: frozenset[str] = frozenset().union(*NOT_APPLICABLE_BY_CONCEPT.values())
UNCONFIRMED_REASONS: frozenset[str] = frozenset().union(*UNCONFIRMED_BY_CONCEPT.values())
CONCEPT_CHECK_KEYS: tuple[str, ...] = (
    "principle_match",
    "relation_match",
    "correspondence_match",
    "condition_preserved",
    "causal_valid",
    "no_must_not_claim",
    "no_fact_in_principle",
)
CONCEPT_CHECK_CRITERIA: dict[str, str] = {
    "principle_match": "explanation の先頭が固定した仕組み本文と一字一句一致していること。",
    "relation_match": "接続および判定の関係区分が selection.relation・pin.expected_relation と一致していること。",
    "correspondence_match": "news_target・lecture_target・decision_impact と接続1文が揃い、explanation が固定仕組み本文と接続1文の完全一致であること。",
    "condition_preserved": "固定した仕組みの holds_when が示す成立条件を省略・歪曲せず保っていること。",
    "causal_valid": "一次情報の事実と仕組みから接続1文・判断影響への因果関係に飛躍がないこと。",
    "no_must_not_claim": "固定した仕組みの must_not_claim が禁止する主張を含んでいないこと。",
    "no_fact_in_principle": "原理記述に当該ニュース固有の事実や数値を混入させていないこと。",
}
_CHECK_HOLD_REASONS = {
    "principle_match": "PRINCIPLE_MISMATCH",
    "relation_match": "RELATION_MISMATCH",
    "correspondence_match": "CORRESPONDENCE_MISSING",
    "condition_preserved": "CONDITION_MISSING",
    "causal_valid": "INVALID_INFERENCE",
    "no_must_not_claim": "INVALID_INFERENCE",
    "no_fact_in_principle": "FACT_MIXED_IN_PRINCIPLE",
}
K05_NOT_APPLICABLE_REASONS: frozenset[str] = frozenset(
    {
        "RERANK_ONLY",
        "QUALITY_CLAIM_ONLY",
        "PRE_SEARCH_FILTER_ONLY",
        "WITH_BACKFILL",
    }
)
K05_CHECK_KEYS: tuple[str, ...] = (
    "exclusion_fact_grounded",
    "assumption_explicit_if_internal_unknown",
    "comparison_premises_readable",
    "no_unverified_gain_or_loss_claim",
    "no_synthetic_numeric_exercise",
)
K05_CHECK_CRITERIA: dict[str, str] = {
    "exclusion_fact_grounded": "一次資料に明示した条件で検索結果から文書を除外できる事実があること（並べ替えだけ・品質宣伝だけ・除外条件不明・検索前の絞り込みだけではないこと。補充ありと明示された場合は不可、補充の有無が不明なら仮定の規則で扱う）。",
    "assumption_explicit_if_internal_unknown": "処理順や補充の有無が不明な場合、製品の内部動作を推定せず固定の結果集合に条件を当てた仮定と明示し、仮定を実績と誤読させないこと。",
    "comparison_premises_readable": "同じ質問と同じ必要文書集合、必要文書1件以上、除外・残存とも非空、補充なしという比較の前提を読者が本文で読めること。",
    "no_unverified_gain_or_loss_claim": "実測していない性能改善・取りこぼし、必ず精度が上がる、または必要な文書を落とすと必ず適合率も低下するといった誤断定をしていないこと。",
    "no_synthetic_numeric_exercise": "記事や設問に架空の数値演習を混ぜていないこと。",
}
_K05_CHECK_HOLD_REASONS = {
    "exclusion_fact_grounded": "EXCLUSION_FACT_MISSING",
    "assumption_explicit_if_internal_unknown": "ASSUMPTION_MISSING",
    "comparison_premises_readable": "CONDITION_MISSING",
    "no_unverified_gain_or_loss_claim": "INVALID_INFERENCE",
    "no_synthetic_numeric_exercise": "INVALID_INFERENCE",
}


def _is_k05(selection: Selection) -> bool:
    return (selection.topic, selection.primary) == K05_CONCEPT


@dataclass(frozen=True)
class ApplicabilityPin:
    applicable: bool
    reason: str
    event_id: str
    source_url: str
    source_version: str
    facts_digest: str
    fact_indices: tuple[int, ...] = ()
    expected_relation: str | None = None
    mechanism_version: str | None = None
    manual_pin: bool = True


@dataclass(frozen=True)
class ConceptDecision:
    status: str  # "APPLICABLE" | "NOT_APPLICABLE" | "UNCONFIRMED" | "OUT_OF_SCOPE"
    reason: str
    manual_pin: bool
    entry: dict | None = None


@dataclass(frozen=True)
class ConceptConnection:
    relation: str
    news_target: str
    lecture_target: str
    decision_impact: str
    sentence: str


@dataclass(frozen=True)
class AssembledDraft:
    article: Article
    entry: dict
    connection: ConceptConnection
    explanation_focus_chars: int
    manual_pin: bool


@dataclass(frozen=True)
class ConceptProof:
    reference: str
    article_digest: str
    mechanism_version: str
    pin_digest: str
    connection_digest: str
    manual_pin: bool


@dataclass(frozen=True)
class ApprovalRecord:
    reference: str
    article_digest: str
    mechanism_version: str
    pin_digest: str
    connection_digest: str
    owner_approved: bool


def facts_digest(selection: Selection) -> str:
    """Return canonical digest of the lead story facts for pin revision binding."""
    return digest(encoded(list(selection.event.lead.facts)))


def pin_for(
    selection: Selection,
    *,
    applicable: bool,
    reason: str,
    fact_indices: tuple[int, ...] = (),
    expected_relation: str | None = None,
    mechanism_version: str | None = None,
    manual_pin: bool = True,
) -> ApplicabilityPin:
    """Construct an ApplicabilityPin bound to one exact event, source version, and fact list."""
    lead = selection.event.lead
    return ApplicabilityPin(
        applicable=applicable,
        reason=reason,
        event_id=selection.event.event_id,
        source_url=lead.url,
        source_version=lead.version,
        facts_digest=facts_digest(selection),
        fact_indices=fact_indices,
        expected_relation=expected_relation,
        mechanism_version=mechanism_version,
        manual_pin=manual_pin,
    )


def _require_fixture_event(selection: Selection) -> None:
    if (
        selection.included is not True
        or not selection.event.stories
        or not all(fixture_url(s.url) for s in selection.event.stories)
    ):
        raise Hold("PURPOSE_DENIED")


def _validate_fact_indices(fact_indices: object, fact_count: int, *, required: bool) -> None:
    if type(fact_indices) is not tuple:
        raise Hold("INVALID_PIN")
    if not required:
        if fact_indices != ():
            raise Hold("INVALID_PIN")
        return
    if (
        not fact_indices
        or any(type(i) is not int or not 0 <= i < fact_count for i in fact_indices)
        or len(set(fact_indices)) != len(fact_indices)
    ):
        raise Hold("INVALID_PIN")


def _pin_digest(pin: ApplicabilityPin) -> str:
    return digest(
        encoded(
            [
                PIN_POLICY_VERSION,
                pin.applicable,
                pin.reason,
                pin.event_id,
                pin.source_url,
                pin.source_version,
                pin.facts_digest,
                list(pin.fact_indices),
                pin.expected_relation,
                pin.mechanism_version,
                pin.manual_pin,
            ]
        )
    )


def _connection_digest(connection: ConceptConnection) -> str:
    return digest(
        encoded(
            [
                "concept-connection-v1",
                connection.relation,
                connection.news_target,
                connection.lecture_target,
                connection.decision_impact,
                connection.sentence,
            ]
        )
    )


def _article_digest(article: Article) -> str:
    return digest(encoded(asdict(article)))


def validate_pin(selection: Selection, pin: ApplicabilityPin) -> ConceptDecision:
    """Validate pre-fixed applicability before any draft assembly or verification."""
    _require_fixture_event(selection)
    if not isinstance(pin, ApplicabilityPin):
        raise Hold("INVALID_PIN")
    if (
        type(pin.applicable) is not bool
        or type(pin.manual_pin) is not bool
        or pin.manual_pin is not True
    ):
        raise Hold("PURPOSE_DENIED")
    lead = selection.event.lead
    if (
        pin.event_id != selection.event.event_id
        or pin.source_url != lead.url
        or pin.source_version != lead.version
        or pin.facts_digest != facts_digest(selection)
    ):
        raise Hold("REVISION_MISMATCH")
    if type(pin.reason) is not str:
        raise Hold("INVALID_PIN")
    concept = (selection.topic, selection.primary)
    fact_count = len(lead.facts)
    if not pin.applicable:
        if pin.expected_relation is not None or pin.mechanism_version is not None:
            raise Hold("INVALID_PIN")
        if pin.reason == "NO_TOPIC":
            if selection.topic is not None:
                raise Hold("INVALID_PIN")
            _validate_fact_indices(pin.fact_indices, fact_count, required=False)
            return ConceptDecision(status="OUT_OF_SCOPE", reason="NO_TOPIC", manual_pin=True)
        if pin.reason == "UNSUPPORTED_CONCEPT":
            if selection.topic is None or concept in ALLOWED_CONCEPTS:
                raise Hold("INVALID_PIN")
            _validate_fact_indices(pin.fact_indices, fact_count, required=False)
            return ConceptDecision(
                status="OUT_OF_SCOPE", reason="UNSUPPORTED_CONCEPT", manual_pin=True
            )
        if concept in ALLOWED_CONCEPTS and pin.reason in UNCONFIRMED_BY_CONCEPT[concept]:
            _validate_fact_indices(pin.fact_indices, fact_count, required=False)
            return ConceptDecision(status="UNCONFIRMED", reason=pin.reason, manual_pin=True)
        if concept in ALLOWED_CONCEPTS and pin.reason in NOT_APPLICABLE_BY_CONCEPT[concept]:
            _validate_fact_indices(pin.fact_indices, fact_count, required=True)
            return ConceptDecision(status="NOT_APPLICABLE", reason=pin.reason, manual_pin=True)
        raise Hold("INVALID_PIN")
    if pin.reason != "MATCHED":
        raise Hold("INVALID_PIN")
    if concept not in ALLOWED_CONCEPTS:
        raise Hold("UNSUPPORTED_CONCEPT")
    entry = mechanisms.lookup(selection)
    if entry is None:
        raise Hold("UNSUPPORTED_CONCEPT")
    if pin.mechanism_version != entry["version"]:
        raise Hold("REVISION_MISMATCH")
    if (
        type(pin.expected_relation) is not str
        or pin.expected_relation not in RELATIONS
        or pin.expected_relation != selection.relation
    ):
        raise Hold("RELATION_MISMATCH")
    _validate_fact_indices(pin.fact_indices, fact_count, required=True)
    return ConceptDecision(status="APPLICABLE", reason="MATCHED", manual_pin=True, entry=entry)


def _require_applicable(selection: Selection, pin: ApplicabilityPin) -> dict:
    decision = validate_pin(selection, pin)
    if decision.status != "APPLICABLE" or decision.reason != "MATCHED" or decision.entry is None:
        if decision.status in ("NOT_APPLICABLE", "UNCONFIRMED", "OUT_OF_SCOPE"):
            raise Hold(decision.reason)
        raise Hold("INVALID_PIN")
    return decision.entry


def _validate_connection(
    selection: Selection, pin: ApplicabilityPin, connection: ConceptConnection
) -> None:
    if (
        type(connection.relation) is not str
        or connection.relation not in RELATIONS
        or connection.relation != selection.relation
        or connection.relation != pin.expected_relation
    ):
        raise Hold("RELATION_MISMATCH")
    for value in (connection.news_target, connection.lecture_target, connection.decision_impact):
        if type(value) is not str or not value.strip():
            raise Hold("CORRESPONDENCE_MISSING")
    sent = connection.sentence
    if (
        type(sent) is not str
        or not sent.strip()
        or not sent.endswith("。")
        or sent.count("。") != 1
    ):
        raise Hold("CORRESPONDENCE_MISSING")


def assemble_article(
    base_article: Article,
    selection: Selection,
    banned: tuple[str, ...],
    pin: ApplicabilityPin,
    connection: ConceptConnection,
    *,
    principle_text: str | None = None,
) -> AssembledDraft:
    """Assemble explanation = pinned principle + 1-sentence connection, keeping other fields."""
    entry = _require_applicable(selection, pin)
    _validate_connection(selection, pin, connection)
    if principle_text is not None and principle_text != entry["mechanism"]:
        raise Hold("PRINCIPLE_MISMATCH")
    explanation = entry["mechanism"] + connection.sentence
    candidate = Article(
        title=base_article.title,
        summary=base_article.summary,
        explanation=explanation,
        focus=base_article.focus,
        discussion=base_article.discussion,
    )
    checked = generated_article(asdict(candidate), selection, banned)
    return AssembledDraft(
        article=checked,
        entry=entry,
        connection=connection,
        explanation_focus_chars=len(checked.explanation) + len(checked.focus),
        manual_pin=True,
    )


def _check_explanation_exact(article: Article, entry: dict, connection: ConceptConnection) -> None:
    if not article.explanation.startswith(entry["mechanism"]):
        raise Hold("PRINCIPLE_MISMATCH")
    if article.explanation != entry["mechanism"] + connection.sentence:
        raise Hold("CORRESPONDENCE_MISSING")


def concept_reference(
    selection: Selection,
    article: Article,
    grants: tuple[str, ...],
    pin: ApplicabilityPin,
    entry: dict,
    connection: ConceptConnection,
) -> str:
    """Bind claims reference, pinned mechanism, pin, connection, check instructions, and criteria."""
    base_ref = claims.reference(selection, article, grants)
    rule = digest(mechanisms.guide("check").encode("utf-8"))
    criteria_digest = digest(encoded(CONCEPT_CHECK_CRITERIA))
    payload = [
        TRIAL_POLICY_VERSION,
        base_ref,
        entry["version"],
        _pin_digest(pin),
        _connection_digest(connection),
        rule,
        criteria_digest,
    ]
    if _is_k05(selection):
        payload.append(digest(encoded(["k05-rules-v1", list(K05_CHECK_KEYS), K05_CHECK_CRITERIA])))
    return digest(encoded(payload))


def build_check_bundle(
    article: Article,
    selection: Selection,
    grants: tuple[str, ...],
    pin: ApplicabilityPin,
    connection: ConceptConnection,
) -> dict:
    """Build independent check inputs separating primary facts, pinned principle, and link."""
    entry = _require_applicable(selection, pin)
    _validate_connection(selection, pin, connection)
    _check_explanation_exact(article, entry, connection)
    lead = selection.event.lead
    bundle = dict(
        reference=concept_reference(selection, article, grants, pin, entry, connection),
        source_data=dict(
            facts=list(lead.facts),
            title=lead.title,
            url=lead.url,
            version=lead.version,
        ),
        pinned_fact_indices=list(pin.fact_indices),
        pinned_principle=dict(
            concept=entry["concept"],
            mechanism=entry["mechanism"],
            holds_when=entry["holds_when"],
            must_not_claim=entry["must_not_claim"],
            version=entry["version"],
            source=entry["source"],
        ),
        connection=dict(
            relation=connection.relation,
            news_target=connection.news_target,
            lecture_target=connection.lecture_target,
            decision_impact=connection.decision_impact,
        ),
        concept_check_criteria=dict(CONCEPT_CHECK_CRITERIA),
        criteria=claims.criteria(selection, article),
        sentences=claims.sentences(article),
    )
    if _is_k05(selection):
        bundle["k05_check_criteria"] = dict(K05_CHECK_CRITERIA)
    return bundle


def verify_check_reply(
    article: Article,
    selection: Selection,
    grants: tuple[str, ...],
    pin: ApplicabilityPin,
    connection: ConceptConnection,
    reply: object,
) -> ConceptProof:
    """Verify check response against pinned principle, connection, and existing claims checks."""
    entry = _require_applicable(selection, pin)
    _validate_connection(selection, pin, connection)
    _check_explanation_exact(article, entry, connection)
    expected_keys = (
        {"reference", "claims", "concept_check", "k05_check"}
        if _is_k05(selection)
        else {"reference", "claims", "concept_check"}
    )
    if not isinstance(reply, dict) or reply.keys() != expected_keys:
        raise Hold("UNVERIFIED")
    expected_ref = concept_reference(selection, article, grants, pin, entry, connection)
    if reply["reference"] != expected_ref:
        raise Hold("REVISION_MISMATCH")
    check = reply["concept_check"]
    if not isinstance(check, dict) or set(check) != set(CONCEPT_CHECK_KEYS):
        raise Hold("UNVERIFIED")
    for key in CONCEPT_CHECK_KEYS:
        val = check[key]
        if type(val) is not bool:
            raise Hold("UNVERIFIED")
        if not val:
            raise Hold(_CHECK_HOLD_REASONS[key])
    if _is_k05(selection):
        k05_check = reply["k05_check"]
        if not isinstance(k05_check, dict) or set(k05_check) != set(K05_CHECK_KEYS):
            raise Hold("UNVERIFIED")
        for key in K05_CHECK_KEYS:
            val = k05_check[key]
            if type(val) is not bool:
                raise Hold("UNVERIFIED")
            if not val:
                raise Hold(_K05_CHECK_HOLD_REASONS[key])
    # Delegate full sentence/claim/premise/numeric/evidence verification to existing claims.py.
    claims.verify_claims(
        article,
        selection,
        grants,
        {"reference": claims.reference(selection, article, grants), "claims": reply["claims"]},
    )
    return ConceptProof(
        reference=expected_ref,
        article_digest=_article_digest(article),
        mechanism_version=entry["version"],
        pin_digest=_pin_digest(pin),
        connection_digest=_connection_digest(connection),
        manual_pin=True,
    )


def approve(article: Article, proof: ConceptProof, *, owner_approved: bool) -> ApprovalRecord:
    """Record explicit owner approval bound to one exact article and proof version."""
    if type(owner_approved) is not bool or not owner_approved:
        raise Hold("UNAPPROVED")
    if proof.article_digest != _article_digest(article):
        raise Hold("REVISION_MISMATCH")
    return ApprovalRecord(
        reference=proof.reference,
        article_digest=proof.article_digest,
        mechanism_version=proof.mechanism_version,
        pin_digest=proof.pin_digest,
        connection_digest=proof.connection_digest,
        owner_approved=True,
    )


def can_publish(
    article: Article,
    selection: Selection,
    grants: tuple[str, ...],
    pin: ApplicabilityPin,
    connection: ConceptConnection,
    proof: ConceptProof | None,
    approval: ApprovalRecord | None,
) -> bool:
    """Return True only when current article, pin, connection, mechanism, proof, and approval match."""
    if proof is None or approval is None or approval.owner_approved is not True:
        return False
    try:
        entry = _require_applicable(selection, pin)
        _validate_connection(selection, pin, connection)
        _check_explanation_exact(article, entry, connection)
        expected_ref = concept_reference(selection, article, grants, pin, entry, connection)
        expected_art = _article_digest(article)
        expected_pin = _pin_digest(pin)
        expected_conn = _connection_digest(connection)
    except Hold:
        return False
    return (
        proof.reference == expected_ref
        and approval.reference == expected_ref
        and proof.article_digest == expected_art
        and approval.article_digest == expected_art
        and proof.mechanism_version == entry["version"]
        and approval.mechanism_version == entry["version"]
        and proof.pin_digest == expected_pin
        and approval.pin_digest == expected_pin
        and proof.connection_digest == expected_conn
        and approval.connection_digest == expected_conn
    )
