"""Structural and independent evidence checks. Only a human can approve a draft."""

import html
import re
from dataclasses import asdict, dataclass

from pjt03.editorial.calendar_dates import conflicting_dates, separate_dates, year_months
from pjt03.editorial.numeric_notation import (
    interval_mismatches,
    measurement,
    normalize_measurements,
)
from pjt03.editorial.selection import (
    TOPICS,
    Hold,
    Selection,
    check_exclusions,
    exact,
    fold,
    index,
    plain,
)
from pjt03.editorial.token_rates import (
    mismatched_rates,
    needs_rate_context,
    unsupported_word_amount,
)

JP = re.compile(r"[ぁ-んァ-ヶ一-龯]")
WORD = re.compile(r"[a-z0-9]+(?:['-][a-z0-9]+)*")
# Match the longer unit first.
POINT_UNIT = re.compile(
    r"(?:%|パーセント)[ \t]*ポイント|(?:percent(?:age)?[ \t]+points?|%[ \t]*(?:pts?|points?))(?![a-z])"
)
NUMBER = re.compile(
    # Keep a currency prefix in the same span as its amount.
    # Treat short region codes next to $ as part of the symbol. Do not
    # consume linking words in "at $X in and $Y out".
    r"(?:(?<![a-z])(?P<prefix>[+-]?(?:[a-z]{1,3}\$|"
    r"(?!(?:and|at|in|is|to|for|or|of|was|are|on|by|as) )[a-z]{1,3} +\$|\$|usd +)) *"
    r"|(?<![a-z\d]))"
    r"(?P<amount>[+-]?\d+(?:\.\d+)?)\s*(?P<unit>"
    + POINT_UNIT.pattern
    + r"|パーセント|%|percent(?![a-z])|days?(?![a-z])|hours?(?![a-z])|hrs?(?![a-z])|時間|日|ms|milliseconds?|ミリ秒|seconds?|秒|minutes?|分|gb|mb|cases?|件|問|人|倍|(?:[十百千]?[万億兆]|十|百|千)?(?:米|us)?ドル|ユーロ|usd(?![a-z])|円|ポイント|kg|km|tokens?|トークン|weeks?|週間|months?|か月|tb|kb|kwh|khz|mhz|ghz|hz|fps|flops|watts?|ワット)?"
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


def _ungroup(text: str) -> str:
    # Remove only well-formed thousands separators, never arbitrary commas.
    return re.sub(
        r"(?<![\d,])\d{1,3}(?:,\d{3})+(?!\d|,\d)",
        lambda m: m[0].replace(",", ""),
        text,
    )


def quantities(text: str, *, measured_only: bool = False) -> set:
    remainder, values = separate_dates(fold(text))
    normalized = normalize_measurements(_ungroup(remainder))
    # A complete numeric TeX expression in a paper is not a price.
    normalized = re.sub(r"(?<![a-z0-9$])\$([+-]?\d+(?:\.\d+)?)\$(?![$\d])", r" \1 ", normalized)
    for match in NUMBER.finditer(normalized):
        prefix, n, u = match.groups()
        unit = u or ""
        if prefix:
            unit = _currency(match)
        elif unit in ("usd", "usドル"):
            unit = "米ドル"
        if unit in ("ドル", "米ドル", "円", "ユーロ"):
            n = _price(n)
        else:
            n = measurement(match, unit)
        if unit or not measured_only:
            values.add((n, "ポイント" if POINT_UNIT.fullmatch(unit) else UNITS.get(unit, unit)))
    return values


_DOLLARS = {"$": "ドル", "us$": "米ドル", "usd": "米ドル", "usd$": "米ドル"}
_PRICE_END = re.compile(
    r"$|[.,](?!\d)|[;:!?)}、。）」]|[ぁ-ん]|[ \t]+$"
    r"|[ \t]+(?:in|out|input|output|per|for|and|or)\b"
)
# A trailing multiplier may cover the whole list, e.g. "$3 and $5 billion".
_SHARED_SCALE = re.compile(
    r"(?:, +(?:us)?\$[0-9]+(?:\.[0-9]+)?)*,?\s+(?:and|or) +(?:us)?\$[0-9.,]+"
    r"[\s-]*(?:thousand|million|billion|trillion|bn\b|mln\b|[kmbt]\b)"
)


def _currency(match: re.Match) -> str:
    # Unsupported currency/scale combinations cannot ground a plain dollar amount.
    symbol = match["prefix"].strip()
    if re.search(
        r"\b(?:canadian|australian|singapore|hong kong|new zealand) +$",
        match.string[: match.start()],
    ):
        return "無効金額"
    end = match.end("unit") if match["unit"] else match.end("amount")
    if not _PRICE_END.match(match.string, end) or _SHARED_SCALE.match(match.string, end):
        return "無効金額"
    if symbol == "$" and match["unit"] == "usd":
        return "米ドル"
    if match["unit"]:
        return "無効金額"
    return _DOLLARS.get(symbol, "無効金額")


def _price(value: str) -> str:
    # Keep all significant digits. Never round or change model versions.
    return value.rstrip("0").rstrip(".") if "." in value else value


_RATE_VALUE = r"(?:us\$|\$|usd +) *(\d+(?:\.\d+)?)"
_RATE = re.compile(
    r"(?<![a-z0-9.+-])"
    + _RATE_VALUE
    + r" +(?:per +(?:1m|(?:1 +)?million) +|for +)?(input|output|out|in(?= *(?:$|[,.;:/)]|and +(?:us)?\$)))\b"
)
_LABEL = re.compile(
    r"\b((?:cached +)?(?:input|output))(?: (?:price|cost|rate))? *(?:[:=]|is|at)? *" + _RATE_VALUE
)
_RATE_JP = re.compile(
    r"((?:キャッシュ済み)?(?:入力|出力))(?:トークン|側)?(?:料金|価格|単価)? *(?:は|が|を|で|に|[:=])? *"
    r"(?:" + _RATE_VALUE + r"|(\d+(?:\.\d+)?) *(?:米|us)?ドル)"
)


def _role(label: str) -> str:
    if label.startswith(("cached", "キャッシュ")):
        return "cached_in" if label.endswith(("input", "入力")) else "cached_out"
    return "in" if label.startswith(("in", "入力")) else "out"


def _rates(text: str) -> set:
    text = _ungroup(fold(text))
    # "X and Y per million input and output" cannot bind Y to input.
    if re.search(r"\b(?:input|output)\s*(?:/|and|&|,)\s*(?:input|output)\b", text):
        return set()
    rates = {(_price(n), _role(role)) for n, role in _RATE.findall(text)}
    rates.update((_price(n), _role(role)) for role, n in _LABEL.findall(text))
    for label, prefix, suffix in _RATE_JP.findall(text):
        rates.add((_price(prefix or suffix), _role(label)))
    return rates


def conflicting_prices(claim: str, basis: str) -> set:
    """Require a cited rate in the claimed direction, even for an equal amount."""
    text = _ungroup(fold(claim))
    source = _ungroup(fold(basis))
    if needs_rate_context(text, source):
        conflicts = mismatched_rates(text, source)
        if conflicts is not None:
            return {(_price(str(amount)), currency) for currency, _, amount in conflicts}
        # Unsupported amounts (including words with no Arabic numerals)
        # must not turn failed plan matching into an empty mismatch set.
        amounts = {
            (_price(m["amount"]), m["unit"] if m["unit"] in ("円", "ユーロ") else "ドル")
            for m in NUMBER.finditer(text)
            if m["prefix"] or m["unit"] in ("usd", "米ドル", "ドル", "usドル", "円", "ユーロ")
        }
        # Prefer an absent value or currency over a role error on a matching amount.
        return (amounts - evidence_quantities(source)) or amounts or {("", "無効金額")}
    if unsupported_word_amount(text):
        return {("", "無効金額")}
    if not any(marker in text for marker in ("$", "ドル", "usd")):
        return set()
    roles = _rates(text)
    missing = {(n, "ドル") for n, _ in roles - _rates(basis)}
    if any(word in text for word in ("入力", "出力", "インプット", "アウトプット")):
        # An ambiguous list such as "input and output are X and Y" must not
        # pass merely because both dollar amounts appeared in the evidence.
        covered = {m.start(2) if m[2] else m.start(3) for m in _RATE_JP.finditer(text)}
        for row in NUMBER.finditer(text):
            if row.start("amount") in covered:
                continue
            if row["prefix"] or row["unit"] in ("usd", "米ドル", "ドル", "usドル"):
                missing.add((_price(row["amount"]), "ドル"))
    return missing


# Only add 件 for an explicit count noun in the cited source. Never infer it
# from a bare number or a measurement. Require a phrase boundary instead of
# guessing whether a following modifier like "an hour" makes it a rate.
_COUNTED_ITEMS = re.compile(
    r"(?<![\w.,+/-])([0-9]+) (?:short |long )?(?:japanese |english )?"
    r"(?:policy )?(?:questions?|requests?)(?=[ \t]*(?:$|[.,;:!?)]))"
)


def evidence_quantities(text: str) -> set:
    values = {amount for amount in quantities(text) if amount[1] not in ("無効日付", "無効金額")}
    values |= {(n, "ドル") for n, u in values if u == "米ドル"} | year_months(fold(text))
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
    "保持方針": ("retention policy", "retention policies"),
    "成功率": (r"(?:empirical )?success rate", r"(?:empirical )?success rates"),
    "成功条件": (r"(?:empirical )?success criterion", r"(?:empirical )?success criteria"),
    "成功要因": (r"(?:empirical )?success factor", r"(?:empirical )?success factors"),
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
    r"あたり|当たり|につき|ごとに|毎[に秒分時日週月年]|から|[-+~〜～–—±<>≤≥≦≧]|[0-9]、)\s*$"
)
# Require a complete count phrase, not the tail of 'twenty five', a
# range, an approximation, a rate, or a compound such as 'dataset splits'.
_COUNT_LEAD = (
    r"(?:^|\b(?:across|using|compares?|compared|with|on|tested|in|evaluate[ds]?|"
    r"answered|contains?|included|includes|lifted|identified|found|a|the) |"
    r"\b(?:datasets|architectures|models|methods|llms) and )"
)
_COUNT_END = (
    r"(?=$|[.,;:!?)]| (?:and|across|in our|on|were|was|show|showed|guide|inform|spanning|using)\b)"
)


def _translated_measure(claim: str, source: str, n: str, unit: str) -> bool:
    if not re.fullmatch("[1-9][0-9]*", n) or claim.count(n) != 1:
        return False
    if unit == "日":
        # A 14-day trial, not an interval such as 7-14 days.
        if re.search(rf"(?:月|年|/|毎|第|[-~〜])\s*{n}\s*日", claim):
            return False
        # A bare day followed by に or から may be a calendar day.
        if not re.search(
            rf"{n}[ \t]*日(?:間(?![際近隔])|の(?:試用|試験|評価|実施|観測|利用)?期間)", claim
        ):
            return False
        return bool(re.search(rf"(?:{_COUNT_LEAD}|\ban ){n}-day (?=[a-z])", source))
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


# Keep counters and scope words tied to their own noun. "One source"
# alone does not support "only one source", nor a template count a family count.
# A rate can qualify an entire list, as in "(two flags and three checks) per file".
_NO_RATE = r"(?![^.,;:!?]*\bper\b)"
_SPECIFIC_COUNTS = (
    (
        r"(?:つ|か所|箇所)のオープンアクセス先",
        r"(?:^|\b(?:queries|using|across|with) ){word} open-access location{suffix}(?=$|[.,;:]| until\b)",
    ),
    (
        r"種類?のテンプレート",
        r"(?:^|\b(?:from|using|across|with) ){word} template famil{ies}(?=$|[.,;:]| (?:are|were|is|was)\b)",
    ),
    (
        r"つの段階(?!ごと|あたり|ずつ)",
        r"\b(?:audits?|audited|reviewed) {word} stage{suffix} of " + _NO_RATE,
    ),
    (
        r"(?:つ|種類?)の保持方針(?!ごと|あたり|ずつ)",
        r"\bapplying {word} retention polic{ies} to " + _NO_RATE,
    ),
)


def _unique_count(claim: str, n: str) -> bool:
    # Another digit run (e.g. 12) does not repeat the translated count (2).
    return re.findall(r"[0-9]+", claim).count(n) == 1


def _specific_counts(claim: str, source: str) -> set:
    translated = set()
    # A restricted source count must describe the same subset, not all records.
    subset = re.search(
        r"関連記録の([1-9][0-9]?(?:\.[0-9]+)?|100)%は(?:いずれか)?1つの(?:文献源|情報源)"
        r"(?:のみ|だけ)に含まれ(?:る|た|ていた)?(?=$|[、。,.])",
        claim,
    )
    if (
        subset
        and len(re.findall(r"(?<![0-9.,])1(?![0-9.,])", claim)) == 1
        and not _QUALIFIED_COUNT.search(claim[: subset.start()])
    ):
        pct = re.escape(subset[1])
        if re.search(
            rf"(?:^|[.:;] ){pct}% of relevant records appeared in only one source(?=$|[.,;:])",
            source,
        ):
            translated.add(("1", ""))
    for phrase, pattern in _SPECIFIC_COUNTS:
        for m in re.finditer(
            rf"(?<![a-z0-9.,+/-])([1-9]|1[0-2]){phrase}(?![一-龯々ァ-ヿーa-z0-9])", claim
        ):
            n = m[1]
            if not _unique_count(claim, n) or _QUALIFIED_COUNT.search(claim[: m.start()]):
                continue
            match = pattern.format(
                word=_COUNT_WORDS[int(n)],
                suffix="" if n == "1" else "s",
                ies="y" if n == "1" else "ies",
            )
            if re.search(match, source):
                translated.add((n, ""))
    return translated


# Some English counts become 件 in Japanese. Match the full noun and scope in
# this claim and the cited evidence only. A bare number cannot license a new unit.
_RECORD_NOUNS = {
    "生記録": "raw records",
    "関連記録": "relevant records",
    "検証済みpdf": "validated pdfs",
}
_GROUPED = r"(?:[1-9][0-9]{0,2}(?:,[0-9]{3})+|[1-9][0-9]*)"
_RECORD_SOURCE = re.compile(
    rf"(?:^|\b(?:with|using|reduced|from|to|and|included|retrieved) )({_GROUPED}) "
    r"(raw records|relevant records|validated pdfs|queries per source)"
    r"(?=$|[.,;:!?)]| (?:and|to|were)\b)"
)
_RECORD_JP = re.compile(
    rf"(?:(?<![未非])(生記録|関連記録|検証済みpdf) *({_GROUPED}) *件(?!ずつ|ごと|毎|/|あたり|当たり|以上|以下|未満|超|程度|前後|弱|強)"
    rf"|(?<![a-z0-9.,])({_GROUPED}) *件の(生記録|関連記録|検証済みpdf|記録(?=から関連記録))(?![一-龯々ァ-ヿーa-z0-9]|ごと|あたり|ずつ)"
    rf"|(?:各(?:文献源|情報源|源)(?:に|へ)|(?:文献源|情報源)(?:ごとに|あたり)) *({_GROUPED})件"
    r"の(?:検索)?クエリ(?![ァ-ヿー]))"
)


# Recognize a ranked sample and the relevant subset only as an ordered pair.
_SAMPLE = re.compile(
    rf"\bamong ({_GROUPED}) (?:hand-labeled|manually labeled) top-scoring records, "
    rf"({_GROUPED}) were relevant(?=$|[.,;:]| \()"
)
_SAMPLE_JP = re.compile(
    rf"上位({_GROUPED})件を(?:手動|人手)で(?:評価|判定)したところ[、, ]*"
    rf"({_GROUPED})件が関連(?:してい(?:た|ました)|すると判定)(?=$|[。,.])"
)


def _record_counts(claim: str, source: str) -> set:
    valid = {(n.replace(",", ""), noun) for n, noun in _RECORD_SOURCE.findall(source)}
    translated = set()
    for match in _SAMPLE_JP.finditer(claim):
        if _QUALIFIED_COUNT.search(claim[: match.start()]):
            continue
        pair = tuple(n.replace(",", "") for n in match.groups())
        if not any(
            tuple(n.replace(",", "") for n in row) == pair for row in _SAMPLE.findall(source)
        ):
            continue
        if int(pair[1]) < int(pair[0]) and all(
            len(re.findall(rf"(?<![0-9]){n}(?![0-9])", claim.replace(",", ""))) == 1 for n in pair
        ):
            translated.update((n, "件") for n in pair)
    raw_end = None
    for m in _RECORD_JP.finditer(claim):
        jp, records, leading, following, queries = m.groups()
        if leading:
            jp, records = "生記録" if following == "記録" else following, leading
        n = (records or queries).replace(",", "")
        noun = _RECORD_NOUNS[jp] if jp else "queries per source"
        prefix = claim[: m.start()]
        after_raw = jp == "関連記録" and raw_end is not None and prefix[raw_end:] == "から"
        if (n, noun) not in valid or (_QUALIFIED_COUNT.search(prefix) and not after_raw):
            continue
        if len(re.findall(rf"(?<![0-9]){n}(?![0-9])", claim.replace(",", ""))) == 1:
            translated.add((n, "件"))
            if jp == "生記録":
                raw_end = m.end()
    return translated


# Translated classifiers are scoped to an explicit subject in the cited fact.
# For example, profile counts never supply a number of distinct researchers.
_PAPER_ITEMS = {
    "pdf": ("件", "pdf"),
    "テキスト": ("件", "text"),
    "フラグ": ("件", "flag"),
    "チェック": ("件", "check"),
}
_OBJECTS = {
    "研究者プロフィール": ("件", r"(?:openalex )?researcher profiles?"),
    "研究者": ("人", "researchers?"),
    "参加者": ("人", "participants?"),
    "回答者": ("人", "respondents?"),
    "索引の項目": ("件", "index entr(?:y|ies)"),
    **_PAPER_ITEMS,
    "事例": ("件", "cases?"),
    "応答": ("回", "responses?"),
}
_NOUN = "|".join(_OBJECTS)
_OBJECT_COUNT = re.compile(
    rf"(?<![一-龯々ァ-ヿーa-z])({_NOUN})(?:を|は|が)? *([1-9][0-9]*) *(件|人|回)"
    r"(?!ずつ|ごと|毎|/|あたり|当たり|以上|以下|未満|超|程度|前後|弱|強|のうち)"
    rf"|(?<![a-z0-9.,])([1-9][0-9]*) *(件|人|回)の({_NOUN})(?![一-龯々ァ-ヿーa-z0-9]|ごと|あたり|ずつ)"
)
_OBJECT_LEAD = (
    r"(?:^|\b(?:with|using|on|across|in|included|ran|examined|analyzed|checked|"
    r"retrieved|evaluated|sent|returned|recruited|enrolled|surveyed|study of|analysis of) )"
)
_PAPER_ITEM_LEAD = rf"(?:{_OBJECT_LEAD}|\b(?:involving|shows) |(?<!\S)\()"


def _named_counts(claim, source):
    translated, required = set(), set()
    claim, source = _ungroup(claim), _ungroup(source)
    for match in _OBJECT_COUNT.finditer(claim):
        noun, n, counter, leading, other, tail = match.groups()
        if leading:
            noun, n, counter = tail, leading, other
        expected, english = _OBJECTS[noun]
        # "9 cases" and "9 questions" can supply a generic 9件, never 9 PDFs.
        if noun in _PAPER_ITEMS and counter == "件" and not re.search(rf"(?<!\d){n} *件", source):
            required.add((n, counter))
        if counter != expected or not _unique_count(claim, n):
            continue
        if _QUALIFIED_COUNT.search(claim[: match.start()]):
            continue
        number = n
        if len(n) <= 2 and int(n) < len(_COUNT_WORDS):
            word = "one|a single" if n == "1" else _COUNT_WORDS[int(n)]
            number = rf"(?:{n}|{word})"
        lead, end = _OBJECT_LEAD, _COUNT_END
        if noun in _PAPER_ITEMS:
            lead, end = _PAPER_ITEM_LEAD, _COUNT_END + _NO_RATE
            english += "" if n == "1" else "s"
        if re.search(rf"{lead}{number} {english}{end}", source):
            translated.add((n, "" if counter == "回" else counter))
    return translated, required


_STUDY_COUNTS = re.compile(
    r"(?<![a-z0-9.,+/-])([1-9][0-9]*)(?:つ|種類?)?の(手法|データセット)(?![一-龯々ァ-ヿーa-z0-9])"
)


def _swapped_counts(claim: str, source: str) -> set:
    """Catch only an explicit reversal of two unique counts, not ambiguous evidence."""
    pairs = _STUDY_COUNTS.findall(claim)
    if len(pairs) != 2 or len({noun for _, noun in pairs}) != 2:
        return set()
    counts = {noun: n for n, noun in pairs}
    methods, datasets = counts["手法"], counts["データセット"]
    if methods == datasets:
        return set()
    # "methods and" can be both the end of one match and the lead of the next.
    actual = re.findall(rf"(?={_COUNT_LEAD}([1-9][0-9]*) (methods?|datasets?){_COUNT_END})", source)
    if len(actual) == 2 and {(n, noun.rstrip("s")) for n, noun in actual} == {
        (datasets, "method"),
        (methods, "dataset"),
    }:
        return {(methods, ""), (datasets, "")}
    return set()


def unmatched_facts(text: str, basis: str) -> set:
    # Ensure the digit next to the Latin suffix in PDF123件 is not missed.
    jp = re.sub(r"(?i)(pdf)(?=[0-9][0-9,]*件)", r"\1 ", fold(text))
    missing = quantities(jp) - evidence_quantities(basis)
    source = fold(basis)
    claim = fold(text)
    swapped = (
        _swapped_counts(claim, source)
        | interval_mismatches(claim, source)
        | conflicting_dates(claim, source)
        | conflicting_prices(claim, source)
    )
    if not missing and "件" not in claim:
        return swapped
    translated, required = _named_counts(claim, source)
    missing = (missing | required) - translated
    if any(u == "件" for _, u in missing):
        missing -= _record_counts(claim, source)
    missing = {(n, u) for n, u in missing if not _translated_measure(claim, source, n, u)}
    missing -= _specific_counts(claim, source)
    for match in _COUNT_PHRASE.finditer(claim):
        n, noun = match.groups()
        if (n, "") not in missing or not _unique_count(claim, n):
            continue
        if _QUALIFIED_COUNT.search(claim[: match.start()]):
            continue
        word = _COUNT_WORDS[int(n)]
        english = _COUNT_NOUNS[noun][n != "1"]
        if re.search(rf"{_COUNT_LEAD}{word} {english}{_COUNT_END}", source):
            missing.remove((n, ""))
    return missing | swapped


_LABELED = re.compile(  # A name, a label or a year. Common sentence openings do not count.
    r"\b(?!(?:A(?:ll|cross|fter|mong|t)?|By|For|From|In|Of|On|Our|Run|The|These|Those|Us(?:e|ing)"
    r"|With)\b)(\w*[A-Z][\w.-]*|version|phase|type|level|stage|step|table|top)"
    rf" (?=[0-9]|(?:{'|'.join(_COUNT_WORDS[2:])})\b)|\b(?=(?:19|20)[0-9]{{2}} )"
)
_PLURAL_COUNT = re.compile(
    r"((?:\w+ty|hundred|thousand|point|\w+ or|(?:[0-9]+|one|two|three|four|five) to|at least|at most"
    rf"|about|nearly|up to|over|than) (?:and )?)?(?<![\w.,+/-])([0-9]+|{'|'.join(_COUNT_WORDS[2:])}) "
    r"((?!(?:(?:\w*(?:second|byte)|(?:kilo|mega|giga)?bit|(?:kilo|centi|milli)?(?:met(?:er|re)|gram)"
    r"|lit(?:er|re)|year|quarter|decade|mile|yard|pound|ounce|ton|tonne|degree|dollar|euro|cent"
    r"|percentage|point|time|third|\w{3,5}th|dozen|hundred|thousand|\w+illion)s|centuries|inches|halves"
    rf"|was|has|as|its)\b)[a-z]+(?<![sui])s)\b(?![-/]| (?:an?|each|every|hourly|daily)\b){_NO_RATE}"
)
_COUNTER = re.compile(
    r"(?<![a-z0-9.,+/-])([0-9]+) *(?:件|個|種類?|台|基|つ|本|回|段階)(?!ずつ|ごと|毎|/|あたり|当たり"
    rf"|以上|以下|未満|超|程度|前後|弱|強|目|のうち|の(?:{'|'.join((*_COUNT_NOUNS, *_OBJECTS))}))"
)


def same_numbers(missing: set, text: str, basis: str, story) -> set:
    """Drop what the cited facts only write differently. The judge compares the nouns."""
    product = getattr(getattr(story, "announcement", None), "product", "")
    name = rf"(?<![A-Za-z0-9]){re.escape(product)}(?![A-Za-z0-9]|[.,-][0-9]|\s*[個台つ回])"

    def version(match):
        # "Sora 2秒" is a measurement. "Sora 2 日本語版" is not a number of days.
        rest = fold(text[match.end() :]).replace("日本", "、")
        return match[0] if NUMBER.match("1" + rest)["unit"] else " "

    if product and re.search(name, story.title):
        missing = missing - (quantities(text) - quantities(re.sub(name, version, text)))
    claim, source, named = (_ungroup(fold(t)) for t in (text, basis, _LABELED.sub(r"\1-", basis)))
    months = {p: year_months(p[0]) for p in missing if p[1] == "無効日付" and year_months(p[0])}
    missing = missing - set(months) | set().union(*months.values()) - year_months(source)
    counted, found = set(), set()
    for qualified, word, noun in _PLURAL_COUNT.findall(named):
        n = word if word.isdigit() else str(_COUNT_WORDS.index(word))
        counted |= set() if qualified else quantities(f"{n} {noun}")
    for m in _COUNTER.finditer(claim):
        if (m[1], "") in counted and not _QUALIFIED_COUNT.search(claim[: m.start()]):
            found |= {(m[1], unit) for unit in ("", "件") if _unique_count(claim, m[1])}
    found |= {pair for pair in counted if pair[1]}
    return missing - found | missing & _named_counts(claim, source)[1]


@dataclass(frozen=True)
class Article:
    title: str
    summary: str
    explanation: str
    focus: str
    discussion: str


@dataclass(frozen=True)
class SixArticle(Article):
    detail: str
    article_format: str = "six"


@dataclass(frozen=True)
class DetailedArticle(Article):
    detail: str
    significance: str
    example: str


@dataclass(frozen=True)
class LinkedArticle(Article):
    related_note: str


@dataclass(frozen=True)
class LinkedDetailedArticle(DetailedArticle):
    related_note: str


# Preserve the exact fields and hashes of previously approved short articles.
BODY_FIELDS = ("detail", "significance", "example")
ARTICLE_FIELDS = tuple(Article.__dataclass_fields__)


SIX_FIELDS = ("title", "summary", "detail", "explanation", "focus", "discussion")


def article_fields(row: dict) -> tuple[str, ...]:
    if "article_format" in row:
        if row["article_format"] != "six" or row.keys() & {
            "significance",
            "example",
            "related_note",
        }:
            raise Hold("REVIEW_REQUIRED")
        return (*SIX_FIELDS, "article_format")
    base = ARTICLE_FIELDS + BODY_FIELDS if any(k in row for k in BODY_FIELDS) else ARTICLE_FIELDS
    return (*base, "related_note") if "related_note" in row else base


def read_article(row: dict) -> Article:
    fields = article_fields(row)
    if not row.keys() >= set(fields):
        raise Hold("REVIEW_REQUIRED")
    if "article_format" in fields:
        cls = SixArticle
    elif "related_note" in fields:
        cls = LinkedDetailedArticle if "detail" in fields else LinkedArticle
    else:
        cls = DetailedArticle if "detail" in fields else Article
    return cls(**{name: row[name] for name in fields})


def article_text(draft: Article) -> dict[str, str]:
    fields = asdict(draft)
    fields.pop("article_format", None)
    return fields


def story_body(draft: Article) -> dict[str, str]:
    if isinstance(draft, SixArticle):
        return {"detail": draft.detail}
    return {k: getattr(draft, k) for k in BODY_FIELDS} if isinstance(draft, DetailedArticle) else {}


class InvalidNoteFormat(Hold):
    """Only a formatting failure in a generated optional note may be recovered."""


def parse_article(output: object) -> Article:
    if type(output) is not dict:
        raise Hold()
    d = exact(output, " ".join(article_fields(output)))
    if "related_note" in d and (
        not isinstance(d["related_note"], str)
        or not d["related_note"].strip()
        or len(d["related_note"]) > 100
    ):
        raise InvalidNoteFormat()
    data = {
        k: v if k == "article_format" else plain(v, mask_symbols="article_format" in d)
        for k, v in d.items()
    }
    if "article_format" in data:
        focus, prompt = (fold(data[k]) for k in ("focus", "discussion"))
        if (
            len(data["detail"]) > 300
            or fold(data["summary"]) == fold(data["detail"])
            or not 1 <= sum(bool(s.strip()) for s in re.split(r"[。!?]+", focus)) <= 2
            or not re.fullmatch(r"[^。!?]+(?:\?|か。?)", prompt)
        ):
            raise Hold("ARTICLE_FIELDS_INVALID")
    elif "detail" in data:
        sections = [fold(data[k]) for k in ("summary", *BODY_FIELDS)]
        if len(set(sections)) != len(sections) or any(len(data[k]) > 300 for k in BODY_FIELDS):
            raise Hold()
    if "related_note" in data:
        note = fold(data["related_note"])
        if (
            not re.fullmatch(r"[^。!?]+[。!?]", note)
            or re.search(r"第\s*\d+\s*回", note)
            or any(
                note.rstrip("。!?") in fold(data[k])
                for k in ("explanation", "discussion", "focus", "summary")
            )
        ):
            raise InvalidNoteFormat()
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
    if hasattr(draft, "related_note") and (
        not isinstance(selection, Selection)
        or len(selection.related) != 1
        or selection.primary in selection.related
        or not any(selection.related[0] in topic["lectures"] for topic in TOPICS.values())
    ):
        raise Hold("INVALID_LECTURE")
    check_texts(selection, list(article_text(draft).values()), banned)
    return draft


def six_article(output, selection, banned):
    # The model supplies content only. Only the server chooses the edition format.
    return article(
        dict(exact(output, " ".join(SIX_FIELDS)), article_format="six"), selection, banned
    )


def generated_article(output, selection, banned):
    if isinstance(output, dict) and "article_format" in output:
        raise Hold("INVALID_OUTPUT")
    try:
        return article(output, selection, banned)
    except InvalidNoteFormat:
        # Revalidate the entire remaining article. Never bypass unsafe text, copy or judge holds.
        return article({k: v for k, v in output.items() if k != "related_note"}, selection, banned)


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
        for s in (
            draft.explanation,
            draft.focus,
            getattr(draft, "related_note", ""),
            selection_reason,
            *story_body(draft).values(),
        )
    ]
    for option in (choice, reason):
        if any(fragment in text for fragment in grams(compact(option), 10) for text in front):
            raise Hold("ANSWER_HINT")
