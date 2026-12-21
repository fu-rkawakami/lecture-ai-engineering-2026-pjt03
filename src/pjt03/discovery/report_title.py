"""Recognize a vendor's single, versioned product in a release headline."""

import re

VERSION = r"[0-9]{1,4}(?:\.[0-9]{1,4}){0,3}"

# Restrict what may follow the version. Unknown claims, even grammatical
# headlines, stay available for manual review. No open-ended suffix matching.
_FEATURE = re.compile(
    r"(?:(?:new|improved|faster|better|native|advanced|multilingual) )?"
    r"(?:features|tools|layers|capabilities|support|image editing|video editing|"
    r"image generation|video generation|reasoning|coding|translation|tool calling|"
    r"parallel tool calls|file uploads|(?:audio|image|video|voice|PDF|API|file) support)"
    r"(?: (?:to|for) (?:edit images|editors|developers|(?:take on )?(?:pro )?"
    r"(?:image|video) editing))?\.?"
)
_FEATURE_JA = re.compile(
    r"(?:画像編集|動画編集|画像生成|動画生成|音声入力|音声認識|複数ツール|日本語|"
    r"ファイル入力|ツール呼び出し|並列実行|推論|コード生成|翻訳|新機能|レイヤー)"
    r"(?:機能)?(?:に対応|を追加|を強化|を改善|をサポート|が可能に)。?"
)


def report_version(title: str, issuer: str, product: str) -> str | None:
    if len(title) > 120 or not issuer or not product:
        return None
    vendor = re.escape(issuer)
    model = re.escape(product) + rf"[ -]({VERSION})"
    # Match a release verb or an attributed change, never an arbitrary substring.
    launch = (
        rf"{vendor} (?:introduces|announces|launches|releases|unveils|rolls out) "
        rf"{model}(?: (?:with|featuring) (.+))?"
    )
    change = (
        rf"{vendor}['’]s (?:new (?:(?:image|video|language|AI) model )?)?"
        rf"{model} (?:adds|brings|now supports|introduces) (.+)"
    )
    japanese = (
        rf"{vendor}(?:、|が|は) ?(?:「{model}」|{model})を(?:発表|公開|リリース|提供開始)"
        rf"(?:[ 、](.+))?"
    )
    match = re.fullmatch(launch, title) or re.fullmatch(change, title)
    if match:
        version, detail = match.groups()
        if detail and not _FEATURE.fullmatch(detail):
            return None
    elif match := re.fullmatch(japanese, title):
        quoted, plain, detail = match.groups()
        version = quoted or plain
        if detail and not _FEATURE_JA.fullmatch(detail):
            return None
    else:
        return None
    return version
