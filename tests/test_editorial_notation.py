import pytest

from pjt03.editorial.checks import unmatched_facts
from pjt03.editorial.selection import Hold, plain, selection_reason


@pytest.mark.parametrize(
    "text",
    [
        "日本語を含む通常の選定理由です",
        "検索精度の Recall@10 が向上したため選定",
        "評価指標 NDCG@5 で既存手法を上回った",
        "MRR@1 の改善を確認できたため採用",
        "小文字の ndcg@9999 でも安定した結果だった",
        "英数字混在の f1@10 が最も高かった",
    ],
)
def test_selection_reason_allows_valid_texts(text: str) -> None:
    assert selection_reason(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "連絡先は user@example.com まで",
        "担当の @editor に確認済み",
        "詳細は https://example.com/report を参照",
        "結果は Recall@10.example.com で公開",
        "評価は NDCG@5.jp を参照した",
        "検索指標 Recall@0 の改善を確認",
        "検索指標 NDCG@05 の改善を確認",
        "検索指標 MRR@10000 を達成した",
        "検索指標 Recall@abc を確認した",
        "指標 @10 の結果を確認した",
        "指標 Recall@1例.jp",
        "Plain ASCII text only",
    ],
)
def test_selection_reason_rejects_invalid_texts(text: str) -> None:
    with pytest.raises(Hold):
        selection_reason(text)


def test_plain_allows_normal_japanese_text() -> None:
    text = "日本語を含む通常の短文です"
    assert plain(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "検索精度の Recall@10 が向上したため選定",
        "評価指標 NDCG@5 で既存手法を上回った",
        "MRR@1 の改善を確認できたため採用",
        "連絡先は user@example.com まで",
        "担当の @editor に確認済み",
    ],
)
def test_plain_rejects_at_sign_including_metrics(text: str) -> None:
    with pytest.raises(Hold):
        plain(text)


def test_english_counts_require_the_correct_noun_in_the_same_evidence():
    facts = "Across nine recommender architectures and five datasets, the scores varied."
    assert not unmatched_facts("9つの推薦モデルと5つのデータセットで評価。", facts)
    assert not unmatched_facts("2種類の手法を比較。", "We compared two methods.")
    for phrase in (
        "5つの推薦モデルで評価。",
        "9つのデータセットで評価。",
        "5つの手法を比較。",
        "9つの推薦モデルで9点を獲得。",
        "精度が5%向上。",
        "実験は5日間。",
        "15種類のデータセット。",
        "5つの利用条件。",
        "5つのデータセットで5件。",
    ):
        assert unmatched_facts(phrase, facts)
    assert unmatched_facts("5つのデータセットで評価。", "twenty-five datasets")
    assert unmatched_facts("5つのデータセットで評価。", "five dataset-specific metrics")

    assert unmatched_facts("5つのデータセットで評価。", "twenty five datasets")
    assert unmatched_facts("5つのデータセットで評価。", "one hundred and five datasets")
    assert unmatched_facts("5つのデータセットで評価。", "at least five datasets")

    assert unmatched_facts("5つのデータセットで評価。", "five dataset splits")
    assert unmatched_facts("5つのデータセット分割を比較。", facts)
    assert unmatched_facts("5つのデータセットサイズを比較。", facts)
    assert not unmatched_facts("1つの手法で評価。", "One method was used.")
