"""Structural and independent evidence checks. Only a human can approve a draft."""

import re
from dataclasses import asdict, dataclass

from pjt03.editorial.selection import Hold, Selection, check_exclusions, exact, fold, index, plain

JP = re.compile(r"[ぁ-んァ-ヶ一-龯]")
WORD = re.compile(r"[a-z0-9]+(?:['-][a-z0-9]+)*")
NUMBER = re.compile(
    r"(?<![a-z\d])([+-]?\d+(?:\.\d+)?)\s*(%|ms|milliseconds?|ミリ秒|seconds?|秒|minutes?|分|gb|mb|cases?|件|問|人|倍|ドル|円|ポイント)?"
)
UNITS = {
    "case": "件",
    "cases": "件",
    "ms": "ミリ秒",
    "millisecond": "ミリ秒",
    "milliseconds": "ミリ秒",
    "second": "秒",
    "seconds": "秒",
    "minute": "分",
    "minutes": "分",
}


def grams(seq, n):
    return (seq[i : i + n] for i in range(len(seq) - n + 1))


def copied(source: str, output: str) -> bool:
    original, draft = fold(source), fold(output)
    jp = "".join(draft.split())
    if JP.search(jp) and len(jp) >= 40:
        original_jp = "".join(original.split())
        if any(JP.search(g) and g in original_jp for g in grams(jp, 40)):
            return True
    words = tuple(WORD.findall(draft))
    if len(words) < 20:
        return False
    needles = set(grams(words, 20))
    return any(g in needles for g in grams(tuple(WORD.findall(original)), 20))


def quantities(text: str, *, measured_only: bool = False) -> set:
    # Remove only well-formed thousands separators, never arbitrary commas.
    normalized = re.sub(
        r"(?<![\d,])\d{1,3}(?:,\d{3})+(?!\d|,\d)",
        lambda m: m[0].replace(",", ""),
        fold(text),
    )
    return {(n, UNITS.get(u, u)) for n, u in NUMBER.findall(normalized) if u or not measured_only}


@dataclass(frozen=True)
class Article:
    title: str
    summary: str
    explanation: str
    focus: str
    discussion: str


@dataclass(frozen=True)
class Question:
    topic: str
    situation: str
    choices: tuple[str, ...]
    reasons: tuple[str, ...]
    answer: tuple[int, int]
    rationale: str
    conditions: tuple[str, ...]


def article(output: object, selection: Selection, banned: tuple[str, ...]) -> Article:
    if not selection.included:
        raise Hold("NOT_RELEVANT")
    d = exact(output, "title summary explanation focus discussion")
    draft = Article(**{key: plain(value) for key, value in d.items()})
    check_texts(selection, list(asdict(draft).values()), banned)
    return draft


def check_texts(selection: Selection, fields: list[str], banned: tuple[str, ...]):
    joined = "\n".join(fields)
    check_exclusions(joined, banned)
    if copied("\n".join(selection.event.lead.facts), joined):
        raise Hold("COPY_REVIEW")


def evidence(draft: Article, selection: Selection, verdict: object) -> tuple[tuple[int, ...], ...]:
    checks = exact(verdict, "summary explanation")
    facts = selection.event.lead.facts
    references = []
    for name, text in (
        ("summary", draft.title + "\n" + draft.summary),
        ("explanation", draft.explanation + "\n" + draft.focus),
    ):
        report = exact(checks[name], "verdict evidence")
        if report["verdict"] not in ("一致", "不足", "矛盾"):
            raise Hold()
        if report["verdict"] != "一致":
            raise Hold("CONTRADICTION" if report["verdict"] == "矛盾" else "EVIDENCE_REQUIRED")
        refs = report["evidence"]
        if not isinstance(refs, list) or not refs:
            raise Hold("EVIDENCE_REQUIRED")
        refs = tuple(index(i, len(facts)) for i in refs)
        supported = "\n".join(facts[i] for i in refs)
        if not quantities(text, measured_only=name == "explanation").issubset(
            quantities(supported)
        ):
            raise Hold("NUMBER_MISMATCH")
        references.append(refs)
    return tuple(references)


def triple(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or len(value) != 3:
        raise Hold("INVALID_OPTIONS")
    values = tuple(plain(x) for x in value)
    if len({"".join(fold(x).split()) for x in values}) != 3:
        raise Hold("INVALID_OPTIONS")
    return values


def question(output: object, selection: Selection, banned: tuple[str, ...]) -> Question:
    d = exact(output, "topic situation choices reasons answer rationale conditions")
    if not selection.topic or d["topic"] != selection.topic:
        raise Hold("TOPIC_MISMATCH")
    key = d["answer"]
    if not isinstance(key, list) or len(key) != 2:
        raise Hold("INVALID_OPTIONS")
    q = Question(
        d["topic"],
        plain(d["situation"]),
        triple(d["choices"]),
        triple(d["reasons"]),
        (index(key[0], 3), index(key[1], 3)),
        plain(d["rationale"]),
        triple(d["conditions"]),
    )
    check_texts(
        selection, [q.situation, *q.choices, *q.reasons, q.rationale, *q.conditions], banned
    )
    return q


def check_hints(draft: Article, quiz: Question, selection: Selection) -> None:
    """An independent review threshold, unrelated to the source copying threshold."""

    def compact(value: str) -> str:
        return "".join(c for c in fold(value) if c.isalnum())

    front = [compact(s) for s in (draft.explanation, draft.focus, selection.reason)]
    for option in (quiz.choices[quiz.answer[0]], quiz.reasons[quiz.answer[1]]):
        if any(fragment in text for fragment in grams(compact(option), 10) for text in front):
            raise Hold("ANSWER_HINT")
