import pytest

from pjt03.editorial.checks import unmatched_facts
from pjt03.editorial.selection import (
    Hold,
    UnsafeText,
    plain,
    selection_reason,
    unsafe_text_diagnostic,
)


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


@pytest.mark.parametrize(
    "text",
    [
        "Next.js の開発環境を更新。",
        "「Node.js」を採用した。",
        "実行環境（Node.js）と『Vue.js』の更新。",
        "Vue.js、Next.js の事例を紹介する。",
        "対象は Node.js",
    ],
)
def test_plain_keeps_standalone_technical_terms_verbatim(text: str) -> None:
    assert plain(text) == text
    assert selection_reason(text) == text


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("使い方は https://Node.js を参照", "LINK"),
        ("使い方は //Node.js を参照", "LINK"),
        ("「Node.js」の紹介 www.example.org", "LINK"),
        ("「Node.js」&lt;em&gt;対応&lt;/em&gt;", "MARKUP"),
        ("「Node.js」 @editor に連絡", "MENTION"),
        ("「Node.js」の窓口 user@Node.js", "MENTION"),
        ("「Node.js」\u200bで開発", "CONTROL"),
        ("Next.js の例&#10;", "CONTROL"),
        ("Next.js and Node.js", "NO_JAPANESE"),
        ("対象は Foo.js", "DOMAIN"),
        ("対象は node.js", "DOMAIN"),
        ("対象は Node&#46;js", "DOMAIN"),
        ("対象は Node.js.example", "DOMAIN"),
        ("対象は Node.js。example", "DOMAIN"),
        ("対象は example.Node.js", "DOMAIN"),
        ("対象は Node.js:8080", "DOMAIN"),
        ("対象は Node.js/guide", "DOMAIN"),
        ("対象は Node.js?x", "DOMAIN"),
        ("対象は [案内](Node.js)", "DOMAIN"),
        ("「Next.js」と example.org", "DOMAIN"),
        ("「Next.js」と Next.js/guide", "DOMAIN"),
    ],
)
def test_unsafe_text_has_only_fixed_diagnostics(text: str, code: str) -> None:
    with pytest.raises(Hold) as caught:
        plain(text)
    exc = caught.value
    assert exc.reason == "UNSAFE_TEXT"
    assert exc.args == ("UNSAFE_TEXT",)
    assert unsafe_text_diagnostic(exc) == code
    assert vars(exc) == {"reason": "UNSAFE_TEXT", "code": code}


def test_unsafe_text_does_not_expose_other_exceptions_or_unknown_codes():
    assert unsafe_text_diagnostic(Hold("UNSAFE_TEXT")) is None
    assert unsafe_text_diagnostic(ValueError("本文")) is None
    assert unsafe_text_diagnostic(UnsafeText("本文")) is None
    assert plain("Next.js", jp=False) == "Next.js"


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


@pytest.mark.parametrize(("n", "word"), [(2, "two"), (3, "three"), (4, "four"), (5, "five")])
def test_translated_count_is_distinct_from_a_digit_in_another_number(n, word):
    facts = f"We compared {word} methods on {10 + n} datasets."
    claim = f"{n}つの手法を{10 + n}のデータセットで比較した。"
    assert not unmatched_facts(claim, facts)
    assert unmatched_facts(claim.replace("手法", "システム"), facts)
    assert unmatched_facts(f"約{claim}", facts)
    assert unmatched_facts(f"{n}つの条件で{claim}", facts)
    assert unmatched_facts(claim.replace(str(10 + n), "99"), facts)


def test_template_count_preserves_a_repeated_number():
    facts = "From two template families, we created 12 requests."
    assert not unmatched_facts("2種のテンプレートから12件の依頼を作成。", facts)
    assert unmatched_facts("2種のテンプレートで2つの手法を評価。", facts)


def test_query_and_record_scope_with_different_counters():
    data = "Using 40 queries per source, we reduced 615 raw records to 51 relevant records."
    assert not unmatched_facts("各源へ40件の検索クエリを送った。", data)
    assert unmatched_facts("各源へ40件ずつ検索した。", data)
    assert unmatched_facts("各源へ40件ずつ検索しなかった。", data)
    assert not unmatched_facts("615件の記録から関連記録51件を得た。", data)
    for claim in ("40件ずつ検索した。", "各源へ40件ずつ配布した。", "615件の記録を得た。"):
        assert unmatched_facts(claim, data)
    assert unmatched_facts("各源へ40件ずつ検索した。", "Using 40 queries in total.")


def test_counter_and_restriction_belong_to_the_specific_noun():
    data = (
        "From four template families we made requests. "
        "A resolver queries two open-access locations. Results appeared in only one source."
    )
    assert not unmatched_facts("2か所のオープンアクセス先。", data)
    assert not unmatched_facts("4種のテンプレート。", "From four template families.")
    subset = "82% of relevant records appeared in only one source."
    statement = "関連記録の82%は1つの文献源のみに含まれる。"
    assert not unmatched_facts(statement, subset)
    assert not unmatched_facts(statement.replace("82", "81"), subset.replace("82", "81"))
    assert unmatched_facts(statement.replace("82", "83"), subset)
    assert unmatched_facts(statement.replace("含まれる", "含まれない"), subset)
    assert unmatched_facts(
        "関連記録は1つの文献源のみに含まれる。", "Seven records appeared in only one source."
    )
    assert unmatched_facts("1つの文献源のみではない。", data)
    assert unmatched_facts("1つの文献源のみ。", "Found in one source.")
    assert unmatched_facts("1つの文献源のみ。", "Not only one source, but several.")
    assert unmatched_facts("4種のテンプレート。", "From four templates.")
    assert unmatched_facts("4種のテンプレート。", "From about four template families.")
    assert unmatched_facts("2か所のデータセット。", data)
    assert unmatched_facts("約2か所のオープンアクセス先。", data)


def test_ranked_sample_preserves_both_counts_and_relation():
    facts = "Among 80 manually labeled top-scoring records, 51 were relevant."
    text = "上位80件を人手で判定したところ51件が関連していた。"
    assert not unmatched_facts(text, facts)
    assert unmatched_facts(text.replace("51", "50"), facts)
    assert unmatched_facts(text.replace("80", "51").replace("ところ51", "ところ80"), facts)
    assert unmatched_facts(text.replace("上位", "下位"), facts)
    assert unmatched_facts(text.replace("関連", "無関係"), facts)
    assert unmatched_facts(text, facts.replace("51 were", "51% were"))


def test_open_access_locations_are_not_counts_of_papers():
    source = "A resolver queries three open-access locations until it finds a file."
    assert not unmatched_facts("3つのオープンアクセス先を調べた。", source)
    assert unmatched_facts("4つのオープンアクセス先を調べた。", source)
    assert unmatched_facts("3つのデータセットを調べた。", source)
    assert unmatched_facts("3つのオープンアクセス先を調べた。", "We found three files.")


def test_record_counts_preserve_object_scope_and_thousands():
    facts = (
        "With 230 queries per source, we reduced 18,450 raw records to 3,215 relevant records "
        "and 2,040 validated PDFs."
    )
    assert not unmatched_facts(
        "各文献源へ230件のクエリを送り、生記録18,450件から関連記録3,215件と検証済みPDF2,040件を取得。",
        facts,
    )
    assert not unmatched_facts("検証済みPDF 2040件を得た。", facts)
    assert not unmatched_facts(
        "18,450件の生記録から関連記録3,215件と検証済みPDF2,040件が得られた。", facts
    )
    for text in (
        "合計230件のクエリを送った。",
        "3,215件の生記録",
        "約3,215件の関連記録",
        "3,215件の関連記録と質問3,215件",
        "質問1件から関連記録3,215件",
        "18,450件の生記録から関連記録18,450件を抽出。",
        "関連記録18,450件",
        "生記録3215件",
        "検証済みPDF3,215件",
        "関連記録3,215件ずつ",
        "検証済みPDF2,041件",
        "未検証済みPDF2,040件",
        "生記録18,45件",
        "関連記録3215件、質問3215件",
    ):
        assert unmatched_facts(text, facts), text
    for evidence in (
        "3215",
        "3215 relevant records per user.",
        "3,215 relevant records/hour",
        "about 3215 relevant records",
        "32,15 relevant records",
        "3,215 raw records",
    ):
        assert unmatched_facts("関連記録3,215件", evidence)


@pytest.mark.parametrize("n", range(2, 6))
def test_reversed_counts_with_both_digits_in_the_reference(n):
    facts = f"We compared {n} methods on {10 + n} datasets."
    assert not unmatched_facts(f"{n}つの手法を{10 + n}のデータセットで比較。", facts)
    assert not unmatched_facts(f"{10 + n}のデータセットで{n}つの手法を比較。", facts)
    reversed_claim = f"{10 + n}の手法を{n}のデータセットで比較。"
    assert unmatched_facts(reversed_claim, facts) == {(str(n), ""), (str(10 + n), "")}
    # Ambiguous sources are left to the claim-level judge.
    assert not unmatched_facts(
        reversed_claim, facts + f" We compared {10 + n} methods on {n} datasets."
    )
