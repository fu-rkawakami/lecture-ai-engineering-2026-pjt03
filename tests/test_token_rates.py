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
