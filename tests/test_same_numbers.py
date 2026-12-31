"""One number written in two notations. Every fact and claim here is fictional."""

from types import SimpleNamespace

import pytest

from pjt03.editorial.claims import Claim, _issues

DATED = "受付開始日は2026年8月14日。締切日は2026年9月1日。"


def held(source, text, *, product="", title="", kind="fact", field="summary"):
    story = SimpleNamespace(
        facts=(source,), title=title, announcement=SimpleNamespace(product=product)
    )
    if kind == "fact":
        rows = (Claim(0, field, text, kind, (0,), (), "一致", "架空の判定"),)
    else:
        rows = (
            Claim(0, "summary", source, "fact", (0,), (), "一致", "架空の判定"),
            Claim(1, field, text, kind, (), (0,), "妥当", "架空の判定"),
        )
    return [issue for claim, issue in _issues(story, rows) if claim.text == text]


@pytest.mark.parametrize(
    ("source", "text"),
    [
        ("It uses two servers.", "2台を使う。"),
        ("It uses two servers.", "2台のサーバーを使う。"),
        ("It ran six jobs.", "6つを実行した。"),
        ("It took two weeks.", "2週間かかった。"),
        ("We ran 40 tests.", "40件を試した。"),
        ("We ran 1,200 tests.", "1,200件を試した。"),
        ("Run 40 tests.", "40件を試した。"),
        ("We used Kairo, and 40 tests passed.", "40件が通った。"),
        ("It covers 2,000 tests.", "2,000件を試した。"),
        ("It has 40 users.", "40件ある。"),  # The judge must compare the nouns.
        ("Released in August 2026.", "2026年8月に公開。"),
        ("Released on August 14, 2026.", "2026年8月に公開。"),
        ("Released in 2026-08.", "2026年8月に公開。"),
        ("2026年8月に公開。", "2026年8月に公開。"),
        (DATED, "受付開始日は2026年8月。"),
    ],
)
@pytest.mark.parametrize("field", ["summary", "explanation"])
def test_same_number_in_another_notation(source, text, field):
    assert not held(source, text, field=field)


@pytest.mark.parametrize(
    ("source", "text"),
    [
        ("It uses two servers.", "3台を使う。"),
        ("It uses two servers.", "2 GBを使う。"),
        ("It uses one server.", "1台を使う。"),
        ("It uses twenty two servers.", "2台を使う。"),
        ("It uses one hundred and two servers.", "2台を使う。"),
        ("It uses one or two servers.", "2台を使う。"),
        ("It uses at least two servers.", "2台を使う。"),
        ("It uses two servers.", "約2台を使う。"),
        ("It uses two servers.", "2台ずつ使う。"),
        ("It uses two servers per region.", "2台を使う。"),
        ("It took two years.", "2台を使う。"),
        ("It took 3 years.", "3件ある。"),
        ("It uses 40 GB.", "40件ある。"),
        ("It reached 40 percent.", "40件ある。"),
        ("It covers 40 miles.", "40件ある。"),
        ("It reached 40 degrees.", "40件ある。"),
        ("It costs 40 dollars.", "40件ある。"),
        ("It took 40 minutes.", "40件ある。"),
        ("The result was 40.", "40件ある。"),
        ("Use 40 test runs.", "40件ある。"),
        ("We ran 40 tests.", "41件ある。"),
        ("In 2026 customers joined.", "2026件ある。"),
        ("We compared Llama 3 models.", "3件を比べた。"),
        ("Llama 3 models were compared.", "3件を比べた。"),
        ("We sold iPhone 15 devices.", "15件ある。"),
        ("It ran phase two trials.", "2件ある。"),
        ("Table 3 lists scores.", "3件ある。"),
        ("Released in August 2026.", "2026年9月に公開。"),
        ("Released in August 2026.", "2025年8月に公開。"),
        ("Released in August 2026.", "2026年8月14日に公開。"),
        ("Released on August 14.", "2026年8月に公開。"),
        ("Released in 2026-13.", "2026年13月に公開。"),
        ("2026年13月に公開。", "2026年13月に公開。"),
        ("2026年8月32日に公開。", "2026年8月32日に公開。"),
        ("Released in August 2026.", "2026年8月32日に公開。"),
    ],
)
def test_different_numbers_stay_held(source, text):
    assert held(source, text)


def test_month_keeps_the_date_role():
    [issue] = held(DATED, "締切日は2026年8月。")
    assert issue.detail["category"] == "DATE_ROLE_MISMATCH"
    assert held("受付開始日は2026年8月。締切日は2026年9月。", "締切日は2026年8月。")


@pytest.mark.parametrize(
    ("source", "text"),
    [("It uses two servers.", "2件必要だ。"), ("We ran 40 tests.", "40件で足りる。")],
)
def test_inferences_keep_the_strict_notation(source, text):
    assert held(source, text, kind="inference", field="explanation")


@pytest.mark.parametrize(
    ("text", "product", "title", "ok"),
    [
        ("Foo 3.5 は速い。", "Foo 3.5", "Foo 3.5 is available", True),
        ("Foo 3.5は5件を処理した。", "Foo 3.5", "Foo 3.5 is available", True),
        ("Foo 3.5は6件を処理した。", "Foo 3.5", "Foo 3.5 is available", False),
        ("Foo 3.6 は速い。", "Foo 3.5", "Foo 3.5 is available", False),
        ("Foo 3.50 は速い。", "Foo 3.5", "Foo 3.5 is available", False),
        ("Foo 3.5.1 は速い。", "Foo 3.5", "Foo 3.5 is available", False),
        ("MyFoo 3.5 は速い。", "Foo 3.5", "Foo 3.5 is available", False),
        ("3.5倍になった。", "Foo 3.5", "Foo 3.5 is available", False),
        ("Foo 3.5は3.5倍になった。", "Foo 3.5", "Foo 3.5 is available", False),
        ("3.5になった。", "Foo 3.5", "Foo 3.5 is available", False),
        ("Foo 3.5 は速い。", "Foo 3.5", "Foo is available", False),
        ("Foo 3.5 は速い。", "Foo 3.5", "Foo 3.50 is available", False),
        ("Foo 3.5 は速い。", "", "Foo 3.5 is available", False),
        *(
            (f"Sora 2{end}", "Sora 2", "Sora 2 is out", True)
            for end in ("は速い。", "を使う。", " 日本語版。")
        ),
        *(
            (f"Sora 2{unit}で動く。", "Sora 2", "Sora 2 is out", False)
            for unit in "秒,分,時間,人,回,ドル,円,%,件,倍,台, GB, ＧＢ, ミリ秒, tokens".split(",")
        ),
        ("Sora 2は2秒で動く。", "Sora 2", "Sora 2 is out", False),
    ],
)
def test_only_the_registered_name_brings_its_version(text, product, title, ok):
    issues = held("It handled 5 requests.", text, product=product, title=title)
    assert (issues == []) is ok


def test_paper_without_an_announcement_has_no_version():
    story = SimpleNamespace(facts=("It is fast.",), title="Foo 3.5", announcement=None)
    row = Claim(0, "summary", "Foo 3.5 は速い。", "fact", (0,), (), "一致", "架空の判定")
    assert list(_issues(story, (row,)))
