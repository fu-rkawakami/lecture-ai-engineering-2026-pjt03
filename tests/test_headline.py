import pytest

from pjt03.editorial.checks import check_headline
from pjt03.editorial.selection import Hold


@pytest.mark.parametrize(
    "title",
    [
        "新型静音ファンの稼働音は従来より静か。",
        "架空大学の研究で新合金の耐食性が明らか",
        "検索語に応じてモデルを選ぶ方法",
        "架空電機が小型投影機「ルミナS」の発売を発表",
        "価格見直しと稼働環境の改善報告",
    ],
)
def test_check_headline_valid(title: str) -> None:
    assert check_headline(title) is None


@pytest.mark.parametrize(
    "title",
    [
        "新仕様はいつ公開?",
        "試作機が登場。何をすべきか？ 新機能を試す",
        "試作機を選ぶなら、何を見落としていないか",
        "精度は向上したのか&#x3f;",
        "次世代機は本当に速い？",
        "今すぐ乗り換えるべきか",
        "なぜ応答が遅くなったのか",
        "設定に抜け漏れはないか",
        "このまま移行してよいか",
        "このモデルを使っていいか",
        "需要は今後も伸びるだろうか",
        "来期に改善されるでしょうか",
        "設計の課題を考えてみよう",
        "導入効果は続くのだろうか。",
        "特集「いま買い替えるべきか」",
        "検証（初期設定は必要ないか。） ",
        "考察「本当に安全なのか」　",
    ],
)
def test_check_headline_raises_hold(title: str) -> None:
    with pytest.raises(Hold, match="HEADLINE_REVIEW"):
        check_headline(title)
