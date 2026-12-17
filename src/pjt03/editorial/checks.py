"""Structural and independent evidence checks. Only a human can approve a draft."""

import html
import re
from dataclasses import asdict, dataclass

from pjt03.editorial.selection import Hold, Selection, check_exclusions, exact, fold, index, plain

JP = re.compile(r"[ぁ-んァ-ヶ一-龯]")
WORD = re.compile(r"[a-z0-9]+(?:['-][a-z0-9]+)*")
# Match the longer unit first. The same span protects claim boundaries in claims.py.
POINT_UNIT = re.compile(
    r"(?:%|パーセント)[ \t]*ポイント|(?:percent(?:age)?[ \t]+points?|%[ \t]*(?:pts?|points?))(?![a-z])"
)
NUMBER = re.compile(
    r"(?<![a-z\d])([+-]?\d+(?:\.\d+)?)\s*("
    + POINT_UNIT.pattern
    + r"|パーセント|%|percent(?![a-z])|days?(?![a-z])|hours?(?![a-z])|hrs?(?![a-z])|時間|日|ms|milliseconds?|ミリ秒|seconds?|秒|minutes?|分|gb|mb|cases?|件|問|人|倍|ドル|円|ポイント|kg|km|tokens?|トークン|weeks?|週間|months?|か月|tb|kb|kwh|khz|mhz|ghz|hz|fps|flops|watts?|ワット)?"
)
UNITS = {
    "week": "週間",
    "weeks": "週間",
    "month": "か月",
    "months": "か月",
    "token": "トークン",
    "tokens": "トークン",
    "watt": "ワット",
    "watts": "ワット",
    "hour": "時間",
    "hours": "時間",
    "hr": "時間",
    "hrs": "時間",
    "day": "日",
    "days": "日",
    "percent": "%",
    "パーセント": "%",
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
    return {
        (n, "ポイント" if POINT_UNIT.fullmatch(u) else UNITS.get(u, u))
        for n, u in NUMBER.findall(normalized)
        if u or not measured_only
    }


# Only add 件 for an explicit count noun in the cited source. Never infer it
# from a bare number or a measurement. Require a phrase boundary instead of
# guessing whether a following modifier like "an hour" makes it a rate.
_COUNTED_ITEMS = re.compile(
    r"(?<![\w.,+/-])([0-9]+) (?:short |long )?(?:japanese |english )?"
    r"(?:policy )?(?:questions?|requests?)(?=[ \t]*(?:$|[.,;:!?)]))"
)


def evidence_quantities(text: str) -> set:
    values = quantities(text)
    for count in _COUNTED_ITEMS.findall(fold(text)):
        if (count, "") in values:
            values.add((count, "件"))
    return values


# A translated count is valid only inside the cited fact. Never turn a
# number word into general-purpose evidence for other claims or inferences.
_COUNT_WORDS = "zero one two three four five six seven eight nine ten eleven twelve".split()
_COUNT_NOUNS = {
    "データセット": ("dataset", "datasets"),
    "推薦モデル": (r"recommender (?:architecture|model)", r"recommender (?:architectures|models)"),
    "手法": ("method", "methods"),
    "検索戦略": ("retrieval strategy", "retrieval strategies"),
    "大規模言語モデル": (r"(?:llm|large language model)", r"(?:llms|large language models)"),
    "システム": (r"(?:evaluated )?system", r"(?:evaluated )?systems"),
}
_COUNT_PHRASE = re.compile(
    r"(?<![a-z0-9.,+/-])([1-9]|1[0-2])(?:つ|種類?)の("
    + "|".join(_COUNT_NOUNS)
    + r")(?![一-龯々ァ-ヿーa-z0-9])"
)
# Do not translate a qualified quantity as an absolute total.
_QUALIFIED_COUNT = re.compile(
    r"(?:約|およそ|ほぼ|少なくとも|(?:多く|少なく)て(?:も)?|おおむね|概ね|第|各|"
    r"(?:最大|最小|最低|最高|平均|上限|下限)(?:で|は|が|でも)?|"
    r"あたり|当たり|につき|ごとに|毎に|から|[-+~〜～–—±<>≤≥≦≧]|[0-9]、)\s*$"
)
# Require a complete count phrase, not the tail of 'twenty five', a
# range, an approximation, a rate, or a compound such as 'dataset splits'.
_COUNT_LEAD = (
    r"(?:^|\b(?:across|using|compares?|compared|with|on|tested|in|evaluate[ds]?|"
    r"answered|contains?|included|includes|lifted|a) |"
    r"\b(?:datasets|architectures|models|methods|llms) and )"
)
_COUNT_END = r"(?=$|[.,;:!?)]| (?:and|across|in our|on|were|was|show|showed|spanning|using)\b)"


def _translated_measure(claim: str, source: str, n: str, unit: str) -> bool:
    if not re.fullmatch("[1-9][0-9]*", n) or claim.count(n) != 1:
        return False
    if unit == "日":
        # A 14-day trial, not an interval such as 7-14 days.
        if re.search(rf"(?:月|年|/|毎|第|[-~〜])\s*{n}\s*日|{n}\s*日(?:目|付|ごと|あたり)", claim):
            return False
        return bool(re.search(rf"{_COUNT_LEAD}{n}-day (?=[a-z])", source))
    if unit == "問":
        if re.search(rf"(?:毎.|当たり|あたり|につき)\s*{n}問|{n}問(?:ずつ|ごと)", claim):
            return False
        noun = "question"
    elif unit == "件" and re.search(rf"{n}件の(?:分類)?課題(?![一-龯々ァ-ヿーa-z0-9])", claim):
        noun = "classification task"
    else:
        return False
    suffix = "" if n == "1" else "s"
    return bool(re.search(rf"{_COUNT_LEAD}{n} {noun}{suffix}{_COUNT_END}", source))


def unmatched_facts(text: str, basis: str) -> set:
    missing = quantities(text) - evidence_quantities(basis)
    if not missing:
        return missing
    source = fold(basis)
    claim = fold(text)
    missing = {(n, u) for n, u in missing if not _translated_measure(claim, source, n, u)}
    for match in _COUNT_PHRASE.finditer(claim):
        n, noun = match.groups()
        if (n, "") not in missing or claim.count(n) != 1:
            continue
        if _QUALIFIED_COUNT.search(claim[: match.start()]):
            continue
        word = _COUNT_WORDS[int(n)]
        english = _COUNT_NOUNS[noun][n != "1"]
        if re.search(rf"{_COUNT_LEAD}{word} {english}{_COUNT_END}", source):
            missing.remove((n, ""))
    return missing


@dataclass(frozen=True)
class Article:
    title: str
    summary: str
    explanation: str
    focus: str
    discussion: str


@dataclass(frozen=True)
class DetailedArticle(Article):
    detail: str
    significance: str
    example: str


# Preserve the exact fields and hashes of previously approved short articles.
BODY_FIELDS = ("detail", "significance", "example")
ARTICLE_FIELDS = tuple(Article.__dataclass_fields__)


def article_fields(row: dict) -> tuple[str, ...]:
    return ARTICLE_FIELDS + BODY_FIELDS if any(k in row for k in BODY_FIELDS) else ARTICLE_FIELDS


def read_article(row: dict) -> Article:
    fields = article_fields(row)
    if not row.keys() >= set(fields):
        raise Hold("REVIEW_REQUIRED")
    cls = DetailedArticle if "detail" in fields else Article
    return cls(**{name: row[name] for name in fields})


def story_body(draft: Article) -> dict[str, str]:
    return {k: getattr(draft, k) for k in BODY_FIELDS} if isinstance(draft, DetailedArticle) else {}


def parse_article(output: object) -> Article:
    if type(output) is not dict:
        raise Hold()
    d = exact(output, " ".join(article_fields(output)))
    data = {k: plain(v) for k, v in d.items()}
    if "detail" in data:
        sections = [fold(data[k]) for k in ("summary", *BODY_FIELDS)]
        if len(set(sections)) != len(sections) or any(len(data[k]) > 300 for k in BODY_FIELDS):
            raise Hold()
    draft = read_article(data)
    check_headline(draft.title)
    return draft


@dataclass(frozen=True)
class Question:
    topic: str
    situation: str
    choices: tuple[str, ...]
    reasons: tuple[str, ...]
    answer: tuple[int, int]
    rationale: str
    conditions: tuple[str, ...]


def check_headline(title: str) -> None:
    """Hold obvious questions. Editors check meaning and source attribution."""
    text = fold(html.unescape(title)).rstrip(" 。.!、」』】)]〉》”’\"'")
    if "?" in text or text.endswith(
        (
            "べきか",
            "のか",
            "ないか",
            "よいか",
            "いいか",
            "だろうか",
            "でしょうか",
            "ますか",
            "ですか",
            "考えてみよう",
        )
    ):
        raise Hold("HEADLINE_REVIEW")


def article(output: object, selection: Selection, banned: tuple[str, ...]) -> Article:
    if not selection.included:
        raise Hold("NOT_RELEVANT")
    draft = parse_article(output)
    check_texts(selection, list(asdict(draft).values()), banned)
    return draft


def check_texts(selection: Selection, fields: list[str], banned: tuple[str, ...]):
    joined = "\n".join(fields)
    check_exclusions(joined, banned)
    if copied("\n".join(selection.event.lead.facts), joined):
        raise Hold("COPY_REVIEW")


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

    check_answer_hints(
        draft, quiz.choices[quiz.answer[0]], quiz.reasons[quiz.answer[1]], selection.reason
    )


def check_answer_hints(
    draft: Article, choice: str, reason: str, selection_reason: str = ""
) -> None:
    def compact(value: str) -> str:
        return "".join(c for c in fold(value) if c.isalnum())

    front = [
        compact(s)
        for s in (draft.explanation, draft.focus, selection_reason, *story_body(draft).values())
    ]
    for option in (choice, reason):
        if any(fragment in text for fragment in grams(compact(option), 10) for text in front):
            raise Hold("ANSWER_HINT")
