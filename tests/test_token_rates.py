"""Fictional Japanese token prices. Keep a direction, scale and plan together."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from lecture_cases import CASES

from pjt03.common.config import Hold
from pjt03.editorial import claims
from pjt03.editorial.checks import unmatched_facts

GOLD = "黄プランは入力100万トークン当たり2ドル、出力100万トークン当たり8ドル。"
BLUE = "青プランは入力100万トークン当たり3ドル、出力100万トークン当たり2ドル。"
INPUT = "黄プランは入力100万トークン当たり2ドル"
BOTH = GOLD + "\n" + BLUE


@pytest.mark.parametrize(
    "claim",
    [
        GOLD,
        BLUE,
        INPUT,
        INPUT.replace("2ドル", "2.00ドルと記載された。"),
        "黄プランが出力100万トークンにつき8ドル",
        "青プランは出力１００万トークンあたり２ドル。",
    ],
)
def test_explicit_rates_are_grounded_per_plan(claim):
    assert not unmatched_facts(claim, BOTH)


@pytest.mark.parametrize(
    "bad",
    [
        "黄プランは入力100万トークン当たり3ドル。",
        "青プランは入力100万トークン当たり2ドル。",
        "黄プランは入力100万トークン当たり8ドル、出力100万トークン当たり2ドル。",
        "黄プランは入力100万トークン当たり2ドル、出力100万トークン当たり2ドル。",
        "黄プランは出力100万トークン当たり2ドル。",
        "黄プランは入力100万トークン当たり2ドル、入力100万トークン当たり2ドル。",
        "黄プランは入力と出力が100万トークン当たり2ドル、8ドル。",
        "黄プランは入力2ドル",
        "入力100万トークン当たり2ドル",
        "出力8ドル",
        "2ドル",
        INPUT + "以上",
        INPUT + "引き",
        INPUT.replace("2ドル", "2米ドル"),
        INPUT.replace("2ドル", "2カナダドル"),
        INPUT.replace("入力", "キャッシュ入力"),
        INPUT.replace("100万", "1万"),
        INPUT.replace("100万", "100"),
        INPUT.replace("100万", "百万"),
        INPUT.replace("黄", "赤"),
        INPUT.replace("2ドル", "2.00000000000000001ドル"),
    ],
)
def test_no_flattening_directions_or_normalizing_away_denominators(bad):
    assert unmatched_facts(bad, BOTH)


@pytest.mark.parametrize(
    "other",
    [
        GOLD.replace("2ドル", "3ドル"),
        "改定後の" + GOLD,
        "割引時はUSD 4",
        "上限は$2",
        GOLD.replace("黄", "旧黄"),
        GOLD.replace("は入力", "は一定件数以下なら入力"),
        GOLD.replace("入力", "キャッシュ済み入力"),
        GOLD.replace("黄", "割引"),
        GOLD.replace("100万", "1万"),
    ],
)
def test_ambiguous_or_conflicting_prices_cannot_be_ignored(other):
    assert unmatched_facts(INPUT, GOLD + "\n" + other)


def test_do_not_drop_scope_or_stitch_rates_across_facts():
    scope = "試験環境で、"
    assert not unmatched_facts(scope + INPUT, scope + GOLD)
    assert unmatched_facts(INPUT, scope + GOLD)
    assert unmatched_facts(INPUT, "黄プランは\n入力100万トークン当たり2ドル。")
    assert unmatched_facts(GOLD, INPUT + "\n黄プランは出力100万トークン当たり8ドル。")


def test_only_the_cited_price_row_or_validated_premise_counts():
    lead = SimpleNamespace(facts=(GOLD, BLUE))
    fact = claims.Claim(0, "summary", INPUT, "fact", (0,), (), "一致", "")
    inference = claims.Claim(1, "example", INPUT, "inference", (), (0,), "妥当", "")
    assert not list(claims._issues(lead, [fact, inference]))
    for pair in (
        [replace(fact, evidence=(1,))],
        [fact, replace(inference, text=INPUT.replace("黄", "青"))],
    ):
        ((_, issue),) = claims._issues(lead, pair)
        assert isinstance(issue, claims.NumberMismatch)
        assert issue.detail["category"] == "PRICE_ROLE_MISMATCH"


def test_splitting_off_a_plan_or_unit_cannot_hide_a_reversed_price():
    c = replace(CASES[-2], facts=(GOLD, BLUE))
    sel = c.selection()
    draft = replace(c.sample("仮定を確認する。"), title=GOLD.replace("2ドル", "3ドル"))
    ref = claims.reference(sel, draft, ("test",))
    row = dict(
        sentence=0, kind="fact", evidence=[1], premise_ids=[], verdict="一致", reason="架空の検査。"
    )
    for i in range(1, len(draft.title)):
        if draft.title[i - 1] == "、":
            continue
        reply = dict(reference=ref, claims=[dict(row, end=i), dict(row, end=None)])
        with pytest.raises(Hold, match="UNCHECKED_TEXT"):
            next(claims.validated_claims(draft, sel, ("test",), reply))


@pytest.mark.parametrize("currency", ["ドル", "米ドル", "円", "ユーロ"])
def test_directions_for_different_currencies_and_particles(currency):
    source = GOLD.replace("ドル", currency).replace("入力", "入力は").replace("黄", "スタンダード")
    assert not unmatched_facts(source, source)
    assert unmatched_facts(source.replace("2" + currency, "8" + currency), source)
    assert unmatched_facts(source.replace("2" + currency, "八" + currency), source)


@pytest.mark.parametrize(
    "claim",
    [
        INPUT.replace("2ドル", "八ドル"),
        INPUT.replace("2ドル", "無料"),
        INPUT.replace("2ドル", "無償"),
        INPUT.replace("2ドル", "2万ドル"),
        INPUT.replace("入力", "入力は").replace("2ドル", "8ドル"),
    ],
)
def test_failed_match_without_a_recognized_amount_must_hold(claim):
    assert unmatched_facts(claim, GOLD)


def test_related_free_or_unknown_prices_are_not_discarded():
    for line in ("黄プランは入力無料", "黄プランは見直し中", "入力料金の改定を検討"):
        assert unmatched_facts(INPUT, GOLD + "\n" + line)
    assert not unmatched_facts(INPUT, GOLD + "\n" + GOLD)
    assert not unmatched_facts(INPUT, GOLD + "\nミドルウェアを更新した。")


def test_whole_plan_with_two_rates_is_verified_as_one_claim():
    from test_lecture_mechanisms import judge_reply

    from pjt03.editorial.checks import Article

    sel = replace(CASES[-2], facts=(GOLD, BLUE)).selection()
    draft = Article(
        "黄プランの単価",
        GOLD,
        "出力の量も確認したい。",
        "利用量はどれだけか。",
        "どのように比較しますか？",
    )
    payload = dict(
        sentences=claims.sentences(draft),
        reference=claims.reference(sel, draft, ("test",)),
        source_data=dict(facts=sel.event.lead.facts),
    )
    reply = judge_reply(payload, "妥当")
    proof = claims.verify_claims(draft, sel, ("test",), reply)
    assert proof.claims[1].text == GOLD
    reply["claims"][1]["evidence"] = [1]
    with pytest.raises(claims.NumberMismatch):
        claims.verify_claims(draft, sel, ("test",), reply)


PUBLICATION = "架空誌によると Palm の通常処理の料金は入力百万トークン当たり三ドル、出力百万トークン当たり六ドル。"
REPORTED = (
    "架空誌の公開記録には、Palm の通常処理の料金が出力百万トークン当たり六ドルと記載されている。"
)


def test_kanji_amount_needs_the_same_published_price_and_mode():
    assert not unmatched_facts(REPORTED, PUBLICATION)
    assert unmatched_facts(REPORTED, PUBLICATION + "\n" + PUBLICATION.replace("六ドル", "五ドル"))


@pytest.mark.parametrize(
    "change",
    [
        ("出力", "入力"),
        ("六ドル", "三ドル"),
        ("六ドル", "六円"),
        ("六ドル", "六十ドル"),
        ("通常", "高速"),
        ("Palm", "Palms"),
        ("架空誌", "別の架空誌"),
        ("百万", "一万"),
    ],
)
def test_reject_changed_attribution_or_rate(change):
    assert unmatched_facts(REPORTED.replace(*change), PUBLICATION)


@pytest.mark.parametrize("mode", ["valid", "switch", "wrong", "reject", "wrong_tail"])
def test_separated_clauses_keep_their_scope_and_evidence(mode):
    from test_lecture_mechanisms import judge_reply

    from pjt03.editorial.checks import Article

    sel = replace(CASES[-2], facts=(GOLD, BLUE)).selection()
    text = GOLD
    if mode == "wrong":
        text = text.replace("2ドル", "3ドル")
    if mode == "wrong_tail":
        text = text.replace("8ドル", "2ドル")
    draft = Article("料金の確認", text, "条件を確認する。", "何を変えるか。", "どんな条件ですか？")
    ref = claims.reference(sel, draft, ("test",))
    payload = dict(
        sentences=claims.sentences(draft),
        reference=ref,
        source_data=dict(facts=sel.event.lead.facts),
    )
    r = judge_reply(payload, "妥当")
    q = r["claims"][1]
    r["claims"][1:2] = [dict(q, end=text.index("、") + 1), dict(q)]
    if mode == "reject":
        r["claims"][2]["verdict"] = "不足"
    if mode == "switch":
        r["claims"][2]["evidence"] = [1]
    if mode == "valid":
        proof = claims.verify_claims(draft, sel, ("test",), r)
        assert "".join(c.text for c in proof.claims if c.field == "summary") == GOLD
    else:
        reason = {"switch": "UNCHECKED_TEXT", "reject": "EVIDENCE_REQUIRED"}.get(
            mode, "NUMBER_MISMATCH"
        )
        with pytest.raises(Hold, match=reason):
            claims.verify_claims(draft, sel, ("test",), r)


@pytest.mark.parametrize(
    "claim, basis",
    [
        (
            "青プランは100万トークン当たり入力2ドル",
            "黄プランは100万トークン当たり入力2ドル、出力8ドル",
        ),
        (REPORTED.replace("六ドル", "六豪ドル"), PUBLICATION),
        (REPORTED.replace("六ドル", "六セント"), PUBLICATION),
        (REPORTED.replace("六ドル", "六ポンド"), PUBLICATION),
        ("出力は三ドル", "$6 per 1M output tokens"),
        (INPUT, GOLD + "\n価格は来月改定"),
        (INPUT, GOLD + "\n単価は地域次第"),
    ],
)
def test_unsupported_rate_syntax_must_not_fall_through_to_amount_checks(claim, basis):
    assert unmatched_facts(claim, basis)


def test_publication_intro_may_be_separated_with_the_same_evidence():
    from test_lecture_mechanisms import judge_reply

    from pjt03.editorial.checks import Article

    sel = replace(CASES[-2], facts=(PUBLICATION, "料金は通常処理のみ。")).selection()
    draft = Article(
        "公表された単価", REPORTED, "出力も考慮する。", "比較条件は何か。", "何を確かめますか？"
    )
    ref = claims.reference(sel, draft, ("test",))
    r = judge_reply(
        dict(
            sentences=claims.sentences(draft),
            reference=ref,
            source_data=dict(facts=sel.event.lead.facts),
        ),
        "妥当",
    )
    q = r["claims"][1]
    q["evidence"] = [0]
    r["claims"][1:2] = [dict(q, end=REPORTED.index("、") + 1), dict(q)]
    proof = claims.verify_claims(draft, sel, ("test",), r)
    assert proof.claims[1].text == "架空誌の公開記録には、"
    assert proof.claims[2].evidence == (0,)


@pytest.mark.parametrize(
    "extra",
    [
        "10月から値上げする",
        "来月から二割引き",
        "来月改定する",
        "キャンペーン終了",
        "契約期間で変更",
        "入力に限る",
        "従量割引を適用",
        "条件あり",
    ],
)
def test_unpriced_qualifiers_are_not_silently_dropped(extra):
    assert unmatched_facts(INPUT, GOLD + "\n" + extra)
    assert unmatched_facts(INPUT, extra + "\n" + GOLD)


@pytest.mark.parametrize("unit", ["100万入力トークン", "入力トークン100万"])
@pytest.mark.parametrize("currency", ["円", "ユーロ"])
def test_unparsed_word_order_does_not_allow_reversed_price(unit, currency):
    basis = f"Palmは{unit}当たり2{currency}、{unit.replace('入力', '出力')}当たり8{currency}"
    assert unmatched_facts(f"Palmは{unit}当たり8{currency}", basis)


@pytest.mark.parametrize(
    "text",
    [
        "出力50万kWの発電所に3億円を投資",
        "入力100万トークン当たりの単価を比較する",
        "出力は3バンドル",
        "出力の第一ハードル",
        "出力先は関東一円",
    ],
)
def test_non_rates_are_not_prices(text):
    assert not unmatched_facts(text, text)


@pytest.mark.parametrize("other", ["資金調達額は2億円。", "講座の参加は無料。"])
def test_non_price_fact_can_cite_another_line(other):
    assert not unmatched_facts(other, GOLD + "\n" + other)
    assert unmatched_facts("出力2ドル", GOLD + "\n" + other)


def test_grouping_and_numbers_in_plan_names():
    grouped = "青2プランは入力1,000,000トークン当たり1,200円"
    flat = grouped.replace(",", "")
    assert not unmatched_facts(grouped, flat)
    assert not unmatched_facts(flat, grouped)
    assert unmatched_facts(grouped, flat.replace("青2", "青3"))
    assert unmatched_facts(grouped.replace("1,200", "1,20"), flat)
    assert not unmatched_facts(
        REPORTED.replace("Palm", "Palm2"), PUBLICATION.replace("Palm", "Palm2")
    )
    assert unmatched_facts(REPORTED.replace("Palm", "Palm2"), PUBLICATION)


@pytest.mark.parametrize("currency", ["ドル", "米ドル", "円", "ユーロ"])
def test_only_wrong_rate_is_diagnosed(currency):
    basis = GOLD.replace("ドル", currency)
    fact = claims.Claim(0, "summary", basis, "fact", (0,), (), "一致", "")
    lead = SimpleNamespace(facts=[basis])
    for amount, category in (("2", "PRICE_ROLE_MISMATCH"), ("9", "VALUE_UNMATCHED")):
        incorrect = basis.replace("8" + currency, amount + currency)
        derived = claims.Claim(1, "example", incorrect, "inference", (), (0,), "妥当", "")
        for checked in ([replace(fact, text=incorrect)], [fact, derived]):
            assert [e.detail["category"] for _, e in claims._issues(lead, checked)] == [category]


def test_split_rate_can_only_be_reassembled_from_all_cited_parts():
    first, tail = GOLD.split("、")
    a = claims.Claim(0, "summary", first + "、", "fact", (0,), (), "一致", "")
    b = replace(a, text=tail)
    c = claims.Claim(1, "example", GOLD, "inference", (), (1, 0), "妥当", "")
    lead = SimpleNamespace(facts=[GOLD])
    assert not list(claims._issues(lead, [a, b, c]))
    for i in (0, 1):
        assert list(claims._issues(lead, [a, b, replace(c, premise_ids=(i,))]))


@pytest.mark.parametrize("verdict", ["不足", "矛盾"])
@pytest.mark.parametrize("evidence", [[0], [], [1]])
def test_rejected_tail_never_marks_the_correct_head(verdict, evidence):
    from test_lecture_mechanisms import judge_reply

    from pjt03.editorial.checks import Article

    sel = replace(CASES[-2], facts=(GOLD, BLUE)).selection()
    text = GOLD.replace("8ドル", "9ドル")
    draft = Article("料金の確認", text, "条件を確認する。", "何を変えるか。", "どんな条件ですか？")
    r = judge_reply(
        dict(
            sentences=claims.sentences(draft),
            reference=claims.reference(sel, draft, ("test",)),
            source_data=dict(facts=sel.event.lead.facts),
        ),
        "妥当",
    )
    q = r["claims"][1]
    r["claims"][1:2] = [
        dict(q, end=text.index("、") + 1),
        dict(q, verdict=verdict, evidence=evidence),
    ]
    args = draft, sel, ("test",), r
    with pytest.raises(claims.JudgeHold) as error:
        claims.verify_claims(*args)
    assert error.value.detail["category"] == verdict
    (finding,) = claims.findings(*args, anchors=True)
    assert finding["category"] == verdict
    assert finding["anchor"] == claims.digest(claims.fold(text.split("、")[1]).encode())


@pytest.mark.parametrize(
    "line", ["来月から半額になる", "20%引き下げ", "二割安", "六月から倍になる", "来月見直す"]
)
def test_price_change_without_amount(line):
    assert unmatched_facts(INPUT, GOLD + "\n" + line)


@pytest.mark.parametrize("currency", ["円", "ユーロ", "元"])
def test_direction_without_token_unit(currency):
    source = f"入力料金は2{currency}、出力料金は8{currency}"
    assert not unmatched_facts(source, source)
    assert unmatched_facts(f"入力料金は8{currency}、出力料金は2{currency}", source)
    assert unmatched_facts(
        f"入力100万トークンで8{currency}、出力100万トークンで2{currency}", source
    )


def test_word_amount_after_possessive():
    assert unmatched_facts("入力の料金は三ドル", "入力の料金は六ドル")


def test_group_mismatch_does_not_anchor_the_first_clause():
    first, tail = GOLD.split("、")
    a = claims.Claim(0, "summary", first + "、", "fact", (0,), (), "一致", "")
    b = replace(a, text=tail.replace("8ドル", "9ドル"))
    lead = SimpleNamespace(facts=[GOLD])
    ((anchor, issue),) = claims._issues(lead, [a, b])
    assert anchor.text == a.text + b.text
    assert issue.detail["category"] == "VALUE_UNMATCHED"


@pytest.mark.parametrize("unit", ["円", "万円", "ユーロ", "元"])
@pytest.mark.parametrize("prefix", ["約", "ほぼ", "およそ", "通常は"])
def test_distant_or_approximate_rates_do_not_match_by_amount_alone(prefix, unit):
    text = f"入力料金は{prefix}2{unit}、出力料金は{prefix}8{unit}"
    assert unmatched_facts(text, text.translate(str.maketrans("28", "82")))


def test_currency_words_are_not_always_amounts():
    assert unmatched_facts("出力料金は通常三ドル", "$6 per 1M output tokens")
    assert unmatched_facts("出力は約三ドル", "$6 per 1M output tokens")
    for text in ("入力を一元管理する", "トークン使用量を一元管理する", "入力を一元化した"):
        assert not unmatched_facts(text, text)
    assert unmatched_facts(INPUT, GOLD + "\n来月から安くなる")
