"""Fictional rates. Keep amounts, model names and percentages separate."""

import pytest

from pjt03.editorial.checks import quantities, unmatched_facts


@pytest.mark.parametrize(
    ("claim", "source"),
    [
        ("費用は0.5ドル。", "It costs $0.50."),
        ("費用は0.50米ドル。", "It costs US$0.5."),
        ("料金は０．５０米ドル。", "The price is USD 0.50."),
        ("入力0.50ドル、出力2ドル", "API at $0.5 in and $2.00 out"),
        ("入力は$0.5、出力は$2", "API at $0.50 in and $2 out"),
        ("合計1,200ドル", "Total $1,200.00."),
    ],
)
def test_grounded_prices(claim, source):
    assert not unmatched_facts(claim, source)


@pytest.mark.parametrize(
    ("claim", "source"),
    [
        ("費用は0.50ドル。", "The score is 0.50."),
        ("費用は0.50ドル。", "Released Model 0.50 preview."),
        ("0.50", "It costs $0.50."),
        ("0.50ドル", "It costs A$0.50."),
        ("0.50ドル", "It costs HK$0.50."),
        ("0.50ドル", "It costs CAD $0.50."),
        ("0.50米ドル", "It costs $0.50."),
        ("0.50ドル", "It costs -$0.50."),
        ("0.50ドル", "It costs $0.50 million."),
        ("0.50ドル", "It costs $0.50M."),
        ("0.50ドル", "It costs $0.50%."),
        ("0.50ドル", "The cost is $0.50,2."),
        ("0.50ユーロ", "It costs $0.50."),
        ("0.50円", "It costs $0.50."),
        ("5ドル", "It costs $0.50."),
        ("0.05ドル", "It costs $0.50."),
        ("0.5ドル", "It costs $0.50000000000000001."),
        ("0.50%", "It costs $0.50."),
        ("Ver 1.1", "Ver 1.10"),
        ("入力2ドル、出力0.5ドル", "API at $0.50 in and $2 out"),
        ("出力は$0.50", "API at $0.50 in and $2 out"),
        ("100万トークン当たり0.50ドル", "API at $0.50 in"),
        ("4月23日まで無料", "Free through 23 April"),
    ],
)
def test_unsupported_prices_or_conditions(claim, source):
    assert unmatched_facts(claim, source)


def test_price_is_measured_but_version_is_not():
    assert quantities("Model 0.50 costs $0.50", measured_only=True) == {("0.5", "ドル")}
    assert quantities("費用は0.5ドル", measured_only=True) == {("0.5", "ドル")}


@pytest.mark.parametrize(
    ("text", "category"),
    [
        ("出力0.50ドル", "PRICE_ROLE_MISMATCH"),
        ("4月23日まで無料", "INCOMPLETE_OR_INVALID_DATE"),
        ("出力2.50ドル", "VALUE_UNMATCHED"),
    ],
)
def test_price_diagnostics_are_closed(text, category):
    from types import SimpleNamespace

    from pjt03.editorial.claims import Claim, _issues

    lead = SimpleNamespace(facts=["Free through 23 April, then $0.50 in and $2 out"])
    claim = Claim(0, "summary", text, "fact", (0,), (), "一致", "")
    (finding,) = [issue.detail for _, issue in _issues(lead, [claim])]
    assert finding == dict(field="summary", sentence=0, kind="fact", category=category)


def test_inference_must_use_its_own_premises_and_preserve_direction():
    from types import SimpleNamespace

    from pjt03.editorial.claims import Claim, _issues

    lead = SimpleNamespace(facts=["API at $0.50 in and $2 out"])
    claim = Claim(0, "summary", "入力0.5ドル、出力2ドル", "fact", (0,), (), "一致", "")
    wrong = Claim(1, "example", "入力2ドルなら", "inference", (), (0,), "妥当", "")
    assert [e.detail["category"] for _, e in _issues(lead, [claim, wrong])] == [
        "PRICE_ROLE_MISMATCH"
    ]


@pytest.mark.parametrize(
    "source",
    ["Input: $0.50, output: $2", "$0.50 input and $2 output", "Input: US$0.50, output: US$2"],
)
def test_rate_labels_in_both_orders(source):
    assert not unmatched_facts("入力0.5ドル、出力2ドル", source)
    assert unmatched_facts("入力2ドル、出力0.5ドル", source)


@pytest.mark.parametrize(
    "source", ["$5 CAD", "AU $5", "MXN $5", "$5-billion", "$5 mln", "$5 MM", "$5\nmillion"]
)
def test_uncertain_scale_and_dollar_region(source):
    assert unmatched_facts("5ドル", source)


def test_no_unit_invention():
    assert not unmatched_facts("出力2ドル", "Output is $2 in all regions")
    assert not unmatched_facts("2ドル", "The price is $2 USD.")
    assert unmatched_facts("5万ドル", "5 models")
    assert unmatched_facts("5ユーロ", "5 models")


@pytest.mark.parametrize(
    ("claim", "source"),
    [
        ("入力15ドル、出力3ドル", "$3 per 1M input tokens, $15 per 1M output tokens"),
        ("入力トークンは2ドル、出力トークンは0.5ドル", "$0.50 in and $2 out"),
        ("入力2,500ドル、出力1,000ドル", "$1,000 input, $2,500 output"),
        ("入力0.1ドル", "Input $1, cached input $0.10"),
        ("入力3ドル", "Prices are $3."),
        ("5千万ドル", "5 models"),
        ("1千億ドル", "1 model"),
        ("3ドル", "$3 and $5 billion"),
    ],
)
def test_ambiguous_label_or_scale_is_not_a_grounded_price(claim, source):
    assert unmatched_facts(claim, source)


@pytest.mark.parametrize(
    "claim",
    [
        "入力で2ドル、出力で0.5ドル",
        "入力価格を2ドル、出力価格を0.5ドル",
        "入力と出力はそれぞれ2ドル、0.5ドル",
        "2ドルの入力、0.5ドルの出力",
        "入力2ドル、出力2ドル",
        "出力2ドル、入力にも2ドル",
    ],
)
def test_missing_or_ambiguous_price_directions_are_held(claim):
    assert unmatched_facts(claim, "$0.5 in and $2 out")


@pytest.mark.parametrize(
    "basis",
    ["$0.50 and $2 per million input and output tokens", "$0.50/$2 per 1M input/output"],
)
def test_ambiguous_rate_lists_do_not_confirm_a_direction(basis):
    assert unmatched_facts("入力2ドル", basis)
    assert unmatched_facts("入力0.5ドル、出力2ドル", basis)


def test_numeric_tex_is_not_currency():
    assert not unmatched_facts("対象は3つ", "on $3$ benchmarks")
    assert unmatched_facts("3ドル", "on $3$ benchmarks")
    assert not quantities("$3$", measured_only=True)


@pytest.mark.parametrize(
    ("claim", "source"),
    [
        ("3ドル", "$3, $4 and $5 billion"),
        ("3ドル", "$3 and $5bn"),
        ("5ドル", "Canadian $5"),
        ("インプット2ドル", "$0.5 in and $2 out"),
    ],
)
def test_unknown_rate_format_or_source_currency(claim, source):
    assert unmatched_facts(claim, source)
