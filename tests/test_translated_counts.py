import pytest

from pjt03.editorial.checks import unmatched_facts


@pytest.mark.parametrize(
    ("claim", "evidence"),
    [
        pytest.param(
            "本手法は5つの検索戦略を比較する。",
            "This method compares five retrieval strategies.",
            id="five-retrieval-strategies",
        ),
        pytest.param(
            "実験では3つの大規模言語モデルを評価した。",
            "We evaluated three LLMs in our experiments.",
            id="three-llms",
        ),
        pytest.param(
            "提案手法は24件の課題で検証された。",
            "The proposed approach was tested on 24 classification tasks.",
            id="24-classification-tasks",
        ),
        pytest.param(
            "各参加者は32問に回答した。",
            "Each participant answered 32 questions.",
            id="32-questions",
        ),
        pytest.param(
            "14日の試用期間が提供される。",
            "A 14-day trial is provided.",
            id="14-day-trial",
        ),
    ],
)
def test_unmatched_facts_matched(claim: str, evidence: str) -> None:
    assert unmatched_facts(claim, evidence) == set()


@pytest.mark.parametrize(
    ("claim", "evidence"),
    [
        pytest.param(
            "4つの検索戦略を比較する。",
            "We compare five retrieval strategies.",
            id="wrong-number",
        ),
        pytest.param(
            "処理時間は5秒である。",
            "The processing time is 5 minutes.",
            id="wrong-unit",
        ),
        pytest.param(
            "スループットは毎秒10件である。",
            "Throughput is 10 requests per minute.",
            id="wrong-rate",
        ),
        pytest.param(
            "対象は23件の標本である。",
            "The target consists of thirty-two samples.",
            id="compound-numeral-mismatch",
        ),
        pytest.param(
            "応答時間は10〜20ミリ秒である。",
            "Response time is 10 to 30 milliseconds.",
            id="range-mismatch",
        ),
        pytest.param(
            "合計1000件の記録を解析した。",
            "We analyzed 100 records in total.",
            id="magnitude-mismatch",
        ),
        pytest.param(
            "精度は-5%変化した。",
            "Accuracy changed by +5%.",
            id="sign-mismatch",
        ),
        pytest.param(
            "推論速度は3.5倍になった。",
            "Inference speed improved by 3.2x.",
            id="decimal-mismatch",
        ),
    ],
)
def test_unmatched_facts_mismatched(claim: str, evidence: str) -> None:
    result = unmatched_facts(claim, evidence)
    assert isinstance(result, set)
    assert result


@pytest.mark.parametrize(
    ("claim", "basis"),
    [
        ("3つの大規模言語モデルで評価。", "We evaluated twenty three LLMs."),
        ("3つの大規模言語モデルで評価。", "We evaluated three LLMs per week."),
        ("3つの検索戦略を採用。", "We evaluated three LLMs."),
        ("7つの検索・推論システムに対応。", "Across seven evaluated systems, use varies."),
        ("24件の課題を比較。", "We tested on 24 classification tasks per day."),
        ("24件の課題を比較。", "We tested on 24 classification tasksets."),
        ("24件の画像を評価。", "On 24 classification tasks."),
        ("24件の課題を比較。", "We tested on 124 classification tasks."),
        ("14日の試用期間。", "A 7-14-day trial."),
        ("14日の試用期間。", "A 14-hour trial."),
        ("32問を用意。", "It contains 32 questions per model."),
        ("32問を用意。", "It contains 32.32 questions."),
        ("32問を用意。", "It contains 32 requests."),
    ],
)
def test_ambiguous_count_remains_held(claim, basis):
    assert unmatched_facts(claim, basis)


@pytest.mark.parametrize(
    ("claim", "basis"),
    [
        ("32問に回答。", "Over 32 questions."),
        ("32問に回答。", "32 questions for each model."),
        ("32問に回答。", "32 questions in each session."),
        ("毎時32問を用意。", "32 questions."),
        ("3月14日の試験。", "A 14-day trial in March, 3 tasks."),
        ("14日目に測定。", "A 14-day trial."),
        ("14日ごとに計測。", "A 14-day trial."),
    ],
)
def test_review_rejects_approximations_rates_and_dates(claim, basis):
    assert unmatched_facts(claim, basis)


def test_count_followed_by_a_verb():
    assert not unmatched_facts("5つのデータセット。", "Tests on five datasets show gains.")


@pytest.mark.parametrize("counter", ["つ", "種類", "種"])
def test_count_aliases_keep_the_object(counter):
    claim = f"6{counter}の大規模言語モデルと3{counter}の検索戦略を比較した。"
    assert not unmatched_facts(claim, "We compared three retrieval strategies across six LLMs.")
    assert unmatched_facts(claim, "We compared six retrieval strategies across three LLMs.")


@pytest.mark.parametrize(
    "text",
    [
        "約3種の検索戦略",
        "2〜3種の検索戦略",
        "最大3種の検索戦略",
        "最大で3種の検索戦略",
        "多くて3種の検索戦略",
        "平均3種の検索戦略",
        "最低3種の検索戦略",
        "各3種の検索戦略",
        "≤3種の検索戦略",
        "第3種の検索戦略",
        "少なくとも 3種類の検索戦略",
        "1案件あたり3種の検索戦略",
        "モデルごとに3種の検索戦略",
        "3種の検索戦略群",
        "3種の画像検索戦略",
    ],
)
def test_no_absolute_count_for_qualified_phrase(text):
    assert ("3", "") in unmatched_facts(text, "We evaluated three retrieval strategies.")


def test_qualifiers_on_the_object_are_not_silently_discarded():
    assert unmatched_facts("5種の検索・回答システム", "Across five evaluated systems.")
    assert unmatched_facts(
        "40件の8桁分類課題", "We evaluated 40 classification tasks spanning 8-digit codes."
    )
