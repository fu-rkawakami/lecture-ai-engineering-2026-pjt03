"""Independent, explainable review prompts. A flag never proves a claim false."""

import re

from pjt03.editorial.selection import fold

LABELS = {
    "actor": "実施主体と役割を原文で確認",
    "comparison": "優劣を断定できる範囲と比較条件を確認",
    "cause": "因果関係を裏付ける検証と他の要因を確認",
}
# Review Japanese organisation names absent from the cited passages. Translations
# and abbreviations are common, so this is a request for evidence, not a veto.
_ORG = re.compile(
    r"[一-龯ァ-ヶーa-z0-9]{2,32}(?:大学|研究所|研究室|研究機構|研究センター|財団|協会|株式会社|省|庁)"
    r"(?=が|は|による|の発表|で実施|(?:だ|です|である)(?:[。！？、]|$))"
)
_ABSOLUTE = re.compile(
    r"(?:常に|必ず|例外なく|全ての|すべての|あらゆる|どの条件でも|一貫して)"
    r"[^。！？]{0,36}(?:勝|優れ|優位|上回|高精度|最高|最良|改善|劣)"
    r"|(?:世界|史上|業界)最(?:高|速|大|小)|圧倒的に"
)
# A condition can be dropped or swapped even when all quantities are correct.
# Only flag an explicit alternative for that same condition, metric and direction.
_COMPARISON = re.compile(
    r"([一-龯ァ-ヶーa-z0-9]{1,24})の([一-龯ァ-ヶーa-z0-9]{1,24})は"
    r"([一-龯ァ-ヶーa-z0-9]{1,24})が(高|低|速|遅|多|少)(?:い|く|かった)"
)


def _different_result(text, cited):
    for scope, metric, subject, direction in _COMPARISON.findall(text):
        for sentence in re.split(r"[。！？\n]", cited):
            if metric not in sentence:
                continue
            # scope and direction contain only literal characters from the pattern above.
            pattern = (
                scope + r"では([一-龯ァ-ヶーa-z0-9]{1,24})が" + direction + r"(?:い|く|かった)"
            )
            if any(other != subject for other in re.findall(pattern, sentence)):
                return True
    return False


_CAUSE = re.compile(
    r"(?:原因|主因|要因|因果関係)(?:は(?!不明(?:だ|です|である)?(?:[。！？、]|$))|だ|である|とな|を証明)"
    r"|(?:が|に)起因|をもたら(?:し|す)|につながった|によるもの"
    r"|(?:ために|によって|のおかげで|の結果、)[^。！？]{0,36}(?:向上|上昇|改善|低下|減少|短縮|増加)"
)


def review_flags(claims, facts):
    """Use only cited evidence, never a different source or a later article version."""
    result = []
    keys = [(claim.get("sentence", i), claim["text"]) for i, claim in enumerate(claims)]
    for i, claim in enumerate(claims):
        # Rows for one sentence share its text. Flag its facts once, on all of their evidence.
        rows = [c for c, key in zip(claims, keys, strict=True) if key == keys[i]]
        rows = [c for c in rows if c.get("kind") == "fact"] or rows[:1]
        if claim is not rows[0]:
            continue
        text = "".join(fold(claim["text"]).split())
        refs = sorted({n for c in rows for n in c.get("evidence", ())})
        cited = "".join(fold(facts[n]) for n in refs if 0 <= n < len(facts))
        codes = []
        cited = "".join(cited.split())
        if any(m[0] not in cited for m in _ORG.finditer(text)):
            codes.append("actor")
        if _ABSOLUTE.search(text) or _different_result(text, cited):
            codes.append("comparison")
        if _CAUSE.search(text):
            codes.append("cause")
        result.extend({"claim": i + 1, "code": code} for code in codes)
    return result
