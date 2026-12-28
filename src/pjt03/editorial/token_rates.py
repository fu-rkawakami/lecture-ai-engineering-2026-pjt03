"""Match explicitly denominated Japanese token prices within one named plan or service."""

import re
from decimal import Decimal

# Detection is deliberately broader than parsing. A malformed price must not
# fall through to checking the amount without its direction or denominator.
_KANJI = "〇零一二三四五六七八九十百千万億兆"
_NUM = "0-9" + _KANJI
_LOCAL_UNIT = r"(?:円|ユーロ|元(?!管理|化|的|論|配置|分類)|ウォン|ポンド|ルピー|セント)"
_MONEY_WORD = rf"(?:[米豪加新]ドル|usドル|ドル|{_LOCAL_UNIT}|(?:カナダ|オーストラリア|シンガポール|ニュージーランド)ドル)"
_DIRECTION = r"(?:入力|出力)(?:トークン|側)?(?:の)?(?:料金|単価|価格)? *(?:は|が|を|に|で|:|=)? *(?:約|およそ|ほぼ)? *"
_WORD_PRICE = re.compile(_DIRECTION + rf"[{_KANJI}]+ *{_MONEY_WORD}")
_LOCAL_PRICE = re.compile(
    _DIRECTION + rf"(?:[¥€] *[0-9]|[0-9][0-9.,]*[十百千万億兆]* *{_LOCAL_UNIT})"
)
_SHARED_JP = re.compile(
    r"百万トークン当たり、入力(?:は|が)?[0-9]+(?:[.][0-9]+)?ドル、出力(?:は|が)?[0-9]+(?:[.][0-9]+)?ドル(?:である)?。?"
)
_SHARED_EN = re.compile(
    r"(?:standard pricing is )?\$[0-9]+(?:[.][0-9]+)? per million input tokens and \$[0-9]+(?:[.][0-9]+)? per million output tokens\.?"
)
_MONEY = re.compile(rf"無料|無償|[$€¥]|usd|[{_NUM}] *{_MONEY_WORD}")
_CONTEXT = re.compile(r"プラン|入力|出力|料金|単価|価格|トークン|当たり|あたり|につき")
_QUALIFIER = re.compile(
    r"改定|改訂|変更|割|値上|値下|半額|倍|引き?[上下]げ|オフ|見直|終了|期間|条件|適用|限定|以降|キャッシュ|増額|減額|値引|特価|従量|改正|安く|高く|廃止|[%0-9]"
)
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
_EXCLUDED = re.compile(r"プラン|入力|出力|旧|以外|以下|未満|以上|超|場合")


def monetary(text: str) -> bool:
    return bool(_MONEY.search(text))


def token_price(text: str) -> bool:
    # Direction may occur before, inside or after the token count. Unknown
    # price syntax goes to the strict parser, never to flat amount matching.
    return "トークン" in text and monetary(text)


def unsupported_word_amount(text: str) -> bool:
    return bool(_WORD_PRICE.search(text)) or (
        ("入力" in text or "出力" in text)
        and any(term in text for term in ("料金", "単価", "価格"))
        and bool(re.search(rf"(?<![{_NUM}])[{_KANJI}]+ *{_MONEY_WORD}", text))
    )


def local_price(text: str) -> bool:
    return bool(_LOCAL_PRICE.search(text)) or (
        ("入力" in text or "出力" in text)
        and any(term in text for term in ("料金", "単価", "価格"))
        and bool(re.search(rf"[{_NUM}] *{_LOCAL_UNIT}", text))
    )


def needs_rate_context(text: str, basis: str) -> bool:
    """A bare price cannot borrow its currency or role from a token rate."""
    # Preserve the existing dollar-role check for an explicit shared million.
    if _SHARED_JP.fullmatch(text) and _SHARED_EN.fullmatch(basis):
        return False
    if token_price(text):
        return True
    if not monetary(text):
        return False
    lines = basis.splitlines()
    if not any(token_price(line) for line in lines):
        return local_price(text) and text.strip().removesuffix("。") != basis.strip().removesuffix(
            "。"
        )
    # A separately cited fact (e.g. a funding total) can stand on its own.
    return bool(_CONTEXT.search(text)) or not any(
        text.strip().removesuffix("。") == line.strip().removesuffix("。") and not token_price(line)
        for line in lines
    )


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
    if (
        _EXCLUDED.search(context + label)
        or _QUALIFIER.search(context)
        or re.search(r"改定|改訂|変更|割引|値上|値下|半額|キャッシュ|条件", label)
        or _MONEY.search(context)
    ):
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


def mismatched_rates(claim: str, basis: str) -> set | None:
    """Return only conflicting rates. None means the pricing context is ambiguous."""
    target = _statement(claim)
    if not target:
        return None
    name, context, rates = target
    candidates = []
    for line in basis.splitlines():
        if not (monetary(line) or _CONTEXT.search(line) or _QUALIFIER.search(line)):
            continue
        entry = _statement(line)
        if not entry:
            return None
        if entry[0] == name and entry not in candidates:
            candidates.append(entry)
    if len(candidates) != 1:
        return None
    _, scope, source = candidates[0]
    if context != scope:
        return None
    return {rate for role, rate in rates.items() if source.get(role) != rate}
