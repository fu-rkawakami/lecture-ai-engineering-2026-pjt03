"""Match explicitly denominated Japanese token prices within one named plan or service."""

import re
from decimal import Decimal

# Detection is deliberately broader than parsing. A malformed price must not
# fall through to checking the amount without its direction or denominator.
_KANJI = "〇零一二三四五六七八九十百千万億兆"
_NUM = "0-9" + _KANJI
_TOKEN_UNIT = re.compile(
    rf"(?:入力|出力)(?:側|料金|単価|価格)? *(?:は|が|の|:|を|に|で|=)? *[{_NUM},.]+ *トークン"
)
_MONEY_WORD = r"(?:[ァ-ヶー]{0,8}ドル|[米豪加新]ドル|usドル|円|ユーロ|セント)"
_WORD_PRICE = re.compile(rf"[{_KANJI}] *{_MONEY_WORD}")
_MONEY = re.compile(rf"無料|無償|[$€¥]|usd|[{_NUM}] *{_MONEY_WORD}")
_PLAN = re.compile(
    r"(?P<context>[^。！？!?;\r\n]{1,160}[、の])?"
    r"(?P<name>[一-龯ァ-ヶーa-z0-9]{1,24}プラン)(?:は|が|:)(?P<rates>.+)"
)
# A publication can report the price of one explicitly named processing mode
# without a plan label. Retain both publisher and mode across paraphrases.
_SERVICE = re.compile(
    r"(?P<publisher>[一-龯ァ-ヶーa-z]{1,32})(?:によると、?|の公開記録には、) *"
    r"(?P<name>[a-z][a-z0-9-]{0,31} *の[一-龯ァ-ヶー]{1,16}処理の料金)(?:は|が)(?P<rates>.+)"
)
_RATE = re.compile(
    r"(?P<role>入力|出力) *(?:は|が)? *(?P<unit>[1-9][0-9]{0,8}万?|百万) *トークン"
    r"(?:当たり|あたり|につき) *(?P<amount>(?:0|[1-9][0-9]*)(?:\.[0-9]+)?|[一二三四五六七八九]) *"
    r"(?P<currency>米ドル|ドル|円|ユーロ)"
)
_EXCLUDED = re.compile(
    r"プラン|入力|出力|キャッシュ|割引|改定|変更|旧|以外|以下|未満|以上|超|条件|場合|[0-9]"
)


def monetary(text: str) -> bool:
    return bool(_MONEY.search(text))


def token_price(text: str) -> bool:
    if _TOKEN_UNIT.search(text):
        return monetary(text) or any(
            s in text for s in ("トークン当たり", "トークンあたり", "トークンにつき")
        )
    return "プラン" in text and "トークン" in text and monetary(text)


def unsupported_word_amount(text: str) -> bool:
    return bool(_WORD_PRICE.search(text) and ("入力" in text or "出力" in text))


def _statement(text):
    text = text.strip().removesuffix("。")
    for suffix in ("と記載された", "と記載されている"):
        if text.endswith(suffix):
            text = text.removesuffix(suffix)
            break
    match = _PLAN.fullmatch(text)
    if match:
        context = match["context"] or ""
        label = match["name"].removesuffix("プラン")
    else:
        match = _SERVICE.fullmatch(text)
        if not match:
            return None
        context = match["publisher"]
        label = match["name"]
    if _EXCLUDED.search(context + label) or _MONEY.search(context):
        return None
    rates = {}
    for part in match["rates"].split("、"):
        row = _RATE.fullmatch(part.strip())
        if not row or row["role"] in rates:
            return None
        # Do not infer a scale, convert currencies or round a quoted rate.
        raw = row["amount"]
        amount = Decimal(raw) if raw.isascii() else raw
        rates[row["role"]] = (row["currency"], row["unit"], amount)
    return match["name"], context, rates


def complete_rate(text: str) -> bool:
    return _statement(text) is not None


def supports_rates(claim: str, basis: str) -> bool:
    """A plan name, scope and all quoted rates must agree with a single cited row."""
    target = _statement(claim)
    if not target:
        return False
    name, context, rates = target
    candidates = []
    for line in basis.splitlines():
        if not monetary(line) and not any(k in line for k in ("プラン", "料金", "単価", "価格")):
            continue
        entry = _statement(line)
        if not entry:
            return False
        if entry[0] == name and entry not in candidates:
            candidates.append(entry)
    if len(candidates) != 1:
        return False
    _, scope, source = candidates[0]
    return context == scope and rates.items() <= source.items()
