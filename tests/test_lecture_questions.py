"""Fictional wiring checks, not model responses or learning scores."""

import json
from dataclasses import asdict, replace

import pytest
from lecture_questions import (
    SETTINGS,
    Trial,
    blind_card,
    comparison_plan,
    question_ceiling,
    shuffle_pair,
    solving_card,
    trials,
)
from lecture_round_two import ORIGINAL, ROUND_TWO

from pjt03.common.config import Hold
from pjt03.editorial.checks import DetailedArticle, LinkedArticle


def trial(name="record-a", arm="candidate"):
    case = next(c for c in ROUND_TWO if c.name == name)
    draft = case.sample("判断の前に比較の条件をそろえる。")
    if not case.short:
        draft = DetailedArticle(
            **asdict(draft),
            detail="手法の説明。",
            significance="利用時の注意。",
            example="仮定の事例。",
        )
    return Trial(case, draft, arm)


def stub(t, *, second=False):
    old, new = SETTINGS[t.case.name]
    values = dict(
        reasons=["費用を抑えるため", "利用範囲を保つため", "手順を減らすため"],
        answer=[2, 0] if second else [0, 1],
        rationale="候補ごとの使い方を比較した。",
        conditions=["条件が緩い場合", "利用者が少ない場合", new + "の場合"],
    )
    if not second:
        values.update(
            topic=t.case.topic,
            situation=f"架空の試験を行う。{old}。",
            choices=["範囲を広げる", "処理を分ける", "方式を選び直す"],
        )
    return values


def test_prefilter_and_frozen_inputs():
    assert len(list(trials())) == 8
    assert {(case.name, run) for case, run in trials()} == {
        (n, i) for n in SETTINGS for i in (1, 2)
    }
    t = trial()
    with pytest.raises(Hold, match="NO_DRAFT"):
        replace(t, draft=None)
    with pytest.raises(Hold, match="ARTICLE_FORMAT"):
        replace(t, draft=trial("paper-a").draft)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        replace(t, case=ORIGINAL["record-a"])
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        replace(t, case=ROUND_TWO[-1])
    with pytest.raises(Hold, match="INPUT_TOO_LARGE"):
        replace(t, draft=replace(t.draft, summary="架空" * 2000)).request()


@pytest.mark.parametrize("name", SETTINGS)
def test_both_arms_keep_the_same_evidence_and_change_one_constraint(name):
    t = trial(name)
    base, new = replace(t, arm="baseline").request(), t.request()
    assert base[1] == new[1] and base[0] != new[0]
    old, changed = SETTINGS[name]
    for arm in ("baseline", "candidate"):
        t = replace(t, arm=arm)
        prompt, data = t.request()
        assert old in prompt and changed in prompt
        a = t.assess(json.dumps(stub(t)))
        prompt_b, data_b = t.request(a)
        payload = json.loads(data_b)
        fixed = payload.pop("fixed")
        assert payload == json.loads(data)
        assert fixed == dict(
            topic=a.question.topic,
            situation=a.question.situation.replace(old, changed),
            choices=list(a.question.choices),
        )
        assert old not in prompt_b and "fixed" in prompt_b
        b = t.assess(json.dumps(stub(t, second=True)), a=a)
        assert not (a.normal_hold or a.pair_hold or b.normal_hold or b.pair_hold)
        assert (
            b.question.choices == a.question.choices and b.question.situation == fixed["situation"]
        )
        assert b.question.answer[0] != a.question.answer[0]


@pytest.mark.parametrize(
    "part,reason",
    [("{}", "MODEL_ABSTAINED"), ("[]", "INVALID_OUTPUT"), ('{"a": 0, "a": 1}', "INVALID_OUTPUT")],
)
def test_parse_holds(part, reason):
    t = trial()
    for a in (None, t.assess(json.dumps(stub(t)))):
        assert t.assess(part, a=a).normal_hold == reason


def test_invalid_switches_and_rewrites():
    t = trial()
    qa = stub(t)
    old, new = SETTINGS[t.case.name]
    for situation in (old + old, new, old + new, "指定なし"):
        assert t.assess(json.dumps(dict(qa, situation=situation))).pair_hold == "PAIR_CONSTRAINT"
    for conditions in (
        [new, "別の条件", "他の場合"],
        ["異なる場合", new, new + "の場合"],
        ["候補がない", "別の条件", "他の場合"],
    ):
        result = t.assess(json.dumps(dict(qa, conditions=conditions)))
        assert not result.normal_hold and result.pair_hold == "PAIR_CONDITION"
        with pytest.raises(Hold, match="PAIR_MISMATCH"):
            t.request(result)
    a = t.assess(json.dumps(qa))
    qb = stub(t, second=True)
    for key in ("topic", "choices", "situation"):
        assert t.assess(json.dumps(dict(qb, **{key: qa[key]})), a=a).normal_hold == "INVALID_OUTPUT"
    for wrong in (0, 1):
        assert t.assess(json.dumps(dict(qb, answer=[wrong, 0])), a=a).pair_hold == "PAIR_DECISION"


def test_all_options_checked_without_mixing_diagnostics_with_holds():
    t = trial()
    link = "追加の視点を表す長い文字列"
    summary = "価格比較の出力条件について"
    t = replace(
        t, draft=LinkedArticle(**asdict(replace(t.draft, summary=summary)), related_note=link)
    )
    assert "related_note" not in json.loads(t.request()[1])["draft"]
    raw = stub(t)
    raw["choices"][1] = link
    raw["reasons"][2] = summary
    raw["reasons"][0] = t.case.selection().reason
    q = t.assess(json.dumps(raw))
    assert list(q.hits) == [
        ("choices", 1, "front"),
        ("reasons", 0, "front"),
        ("reasons", 2, "summary"),
    ]
    raw["answer"] = [1, 1]
    held = t.assess(json.dumps(raw))
    assert held.normal_hold == "ANSWER_HINT" and held.hits == q.hits


def test_shuffling_never_changes_the_scored_text_or_conditions():
    t = trial()
    a = t.assess(json.dumps(stub(t)))
    b = t.assess(json.dumps(stub(t, second=True)), a=a)
    a, b = a.question, b.question
    seen = set()
    for seed in range(500):
        pair = shuffle_pair(a, b, seed=seed)
        assert pair == shuffle_pair(a, b, seed=seed)
        assert pair[0].choices == pair[1].choices
        seen.add((pair[0].choices, pair[0].reasons))
        for orig, mixed in zip((a, b), pair, strict=True):
            assert orig.choices[orig.answer[0]] == mixed.choices[mixed.answer[0]]
            assert orig.reasons[orig.answer[1]] == mixed.reasons[mixed.answer[1]]
            assert dict(zip(orig.choices, orig.conditions, strict=True)) == dict(
                zip(mixed.choices, mixed.conditions, strict=True)
            )
            assert set(blind_card(mixed)) == {"choices", "reasons"}
            assert set(solving_card(mixed)) == {"situation", "choices", "reasons"}
    assert len(seen) == 36


def test_frozen_slot_order_and_binding():
    t = trial()
    slots = list(comparison_plan({("record-a", 1): t.draft}))
    assert len(slots) == 16 and len(dict(slots)) == 16
    assert sum(row == "NO_DRAFT" for _, row in slots) == 14
    for name in SETTINGS:
        assert sorted(key[2] for key, _ in slots[::2] if key[0] == name) == [
            "baseline",
            "candidate",
        ]
    assert question_ceiling() == 32 * 46080
    a = t.assess(json.dumps(stub(t)))
    for other in (
        replace(t, arm="baseline"),
        replace(t, run=2),
        replace(t, draft=replace(t.draft, title="変更")),
    ):
        with pytest.raises(Hold, match="PAIR_MISMATCH"):
            other.request(a)
    b = t.assess(json.dumps(stub(t, second=True)), a=a)
    with pytest.raises(Hold, match="PAIR_MISMATCH"):
        t.request(b)


@pytest.mark.parametrize("group", ["choices", "reasons"])
@pytest.mark.parametrize("pos", range(3))
def test_diagnostics_survive_holds(group, pos):
    t = trial()
    raw = stub(t)
    raw[group][pos] = t.case.selection().reason
    a = t.assess(json.dumps(raw))
    assert a.hits == ((group, pos, "front"),)
    if not a.normal_hold:
        b = t.assess(json.dumps(stub(t, second=True)), a=a)
        assert not b.hits


def test_strict_condition_sentence_and_old_value():
    t = trial()
    raw = stub(t)
    old, _ = SETTINGS[t.case.name]
    raw["situation"] = old + "ではない。"
    assert t.assess(json.dumps(raw)).pair_hold == "PAIR_CONSTRAINT"
    raw["situation"] = old + "。条件は１００ トークンとする。"
    assert t.assess(json.dumps(raw)).pair_hold == "PAIR_REVIEW"
    raw["situation"] = old + "。"
    raw["choices"][1] = "100トークンの案を採用する"
    assert t.assess(json.dumps(raw)).pair_hold == "PAIR_REVIEW"


def test_score_keeps_all_slots_and_distinguishes_stages():
    from lecture_questions import SavedReply, score_replies, summarize

    t = trial()
    drafts = {("record-a", 1): t.draft}
    qa = stub(t)
    qb = stub(t, second=True)
    base = replace(t, arm="baseline")
    first = SavedReply(t.reply_key(), json.dumps(qa))
    second = SavedReply(t.reply_key(t.assess(first.raw)), json.dumps(qb))
    replies = {
        ("record-a", 1, "baseline"): (
            SavedReply(base.reply_key(), json.dumps(dict(qa, situation="条件が不明。"))),
            None,
        ),
        ("record-a", 1, "candidate"): (first, second),
    }
    rows = score_replies(drafts, replies, banned=())
    assert len(rows) == 16
    assert rows["paper-a", 1, "candidate"]["a"] == "NO_DRAFT"
    assert summarize(rows) == {
        "baseline": dict(a=1, change=0, b=0, decision=0),
        "candidate": dict(a=1, change=1, b=1, decision=1),
    }
    replies["record-a", 1, "candidate"] = (
        first,
        replace(second, raw=json.dumps(dict(qb, answer=[0, 0]))),
    )
    counts = summarize(score_replies(drafts, replies, banned=()))
    assert counts["candidate"] == dict(a=1, change=1, b=1, decision=0)
    with pytest.raises(Hold, match="INCOMPLETE_PLAN"):
        summarize({})
    with pytest.raises(Hold, match="PAIR_MISMATCH"):
        score_replies({}, replies, banned=())
    for wrong in (
        (second, first),
        (first, first),
        (replace(first, request_key=base.reply_key()), None),
    ):
        with pytest.raises(Hold, match="PAIR_MISMATCH"):
            score_replies(drafts, {("record-a", 1, "candidate"): wrong}, banned=())


def test_question_preflight():
    from lecture_questions import question_preflight

    limit = question_ceiling()
    for funds in (0, limit - 1, True, -1):
        with pytest.raises(Hold, match="BUDGET_BLOCKED"):
            question_preflight(approved=True, smoke_passed=True, available_micros=funds)
    for approval, smoke in ((False, True), (True, False), (1, True)):
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            question_preflight(approved=approval, smoke_passed=smoke, available_micros=limit)
    question_preflight(approved=True, smoke_passed=True, available_micros=limit)
