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
    shuffle_question,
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
    if (group, pos) == ("choices", 2):
        assert not a.normal_hold and a.pair_hold == "PAIR_HINT"
        with pytest.raises(Hold, match="PAIR_MISMATCH"):
            t.request(a)
    elif not a.normal_hold:
        b = t.assess(json.dumps(stub(t, second=True)), a=a)
        assert not b.hits and not b.normal_hold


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


@pytest.mark.parametrize(
    "name, text",
    [
        ("record-a", "1,100トークン"),
        ("record-a", "１，８００ トークン"),
        ("record-a", "1100トークン"),
        ("paper-a", "124MB"),
        ("paper-a", "0.24MB"),
        ("record-a", "1.00トークン"),
        ("bulletin-a", "14件"),
        ("bulletin-a", "17件"),
    ],
)
def test_setting_values_do_not_match_digit_suffixes(name, text):
    t = trial(name)
    raw = stub(t)
    raw["choices"][1] = text + "の案を採用する"
    a = t.assess(json.dumps(raw))
    assert not (a.normal_hold or a.pair_hold or a.hits)


@pytest.mark.parametrize(
    "name,text",
    [
        ("paper-a", "16ビット案は48MB、8ビット案は24MB。"),
        ("bulletin-a", "案Aは4件、案Bは7件。"),
        ("paper-a", "計測条件は共通で、案Aは48MB。"),
        ("release-a", "案Aは型の不一致を検出し、案Bは台帳との不一致も検出する。"),
    ],
)
@pytest.mark.parametrize("arm", ["baseline", "candidate"])
def test_specs_are_not_a_second_constraint(name, text, arm):
    t = trial(name, arm)
    raw = stub(t)
    raw["situation"] += text
    a = t.assess(json.dumps(raw))
    assert not (a.normal_hold or a.pair_hold)
    assert ("situation", 0, "setting") in a.hits
    assert text in json.loads(t.request(a)[1])["fixed"]["situation"]
    raw["situation"] += SETTINGS[name][1] + "。"
    assert t.assess(json.dumps(raw)).pair_hold == "PAIR_REVIEW"


@pytest.mark.parametrize(
    "name,text",
    [
        ("paper-a", "４８ ＭＢに収まるため"),
        ("record-a", "50、100トークンを使い分けるため"),
        ("record-a", "50 800トークンを使い分けるため"),
        ("bulletin-a", "7件を含むため"),
        ("record-a", "100〜200トークンに抑えるため"),
        ("record-a", "100.0トークンを含むため"),
        ("record-a", "100、200トークンを使い分けるため"),
        ("record-a", "100・200トークンを使い分けるため"),
        ("record-a", "100か200トークンにするため"),
        ("record-a", "100もしくは200トークンにするため"),
        ("bulletin-a", "4～6件を取得するため"),
        ("release-a", "防ぎたい誤りは型の不一致だから"),
    ],
)
def test_setting_leak_in_either_reason(name, text):
    t = trial(name)
    first = t.assess(json.dumps(stub(t)))
    for a in (None, first):
        raw = stub(t, second=a is not None)
        raw["reasons"][2] = text
        result = t.assess(json.dumps(raw), a=a)
        assert not result.normal_hold and result.pair_hold == "PAIR_REVIEW"
        assert ("reasons", 2, "setting") in result.hits


def test_release_detection_terms_are_diagnostic():
    t = trial("release-a")
    raw = stub(t)
    raw["choices"][1] = "型の不一致を検出する"
    raw["reasons"][2] = "台帳との不一致も拾えるため"
    a = t.assess(json.dumps(raw))
    assert not (a.normal_hold or a.pair_hold)
    assert a.hits == (("choices", 1, "setting"), ("reasons", 2, "setting"))


def test_unpaired_questions_can_be_shuffled_after_normal_validation():
    t = trial()
    raw = stub(t)
    raw["choices"][2] = t.case.selection().reason
    a = t.assess(json.dumps(raw))
    assert a.pair_hold == "PAIR_HINT" and not a.normal_hold
    q = a.question
    seen = set()
    for seed in range(64):
        shuffled = shuffle_question(q, seed=seed)
        assert shuffled == shuffle_question(q, seed=seed)
        assert shuffled.choices[shuffled.answer[0]] == q.choices[q.answer[0]]
        assert shuffled.reasons[shuffled.answer[1]] == q.reasons[q.answer[1]]
        assert sorted(zip(shuffled.choices, shuffled.conditions, strict=True)) == sorted(
            zip(q.choices, q.conditions, strict=True)
        )
        seen.add(shuffled.choices)
    assert len(seen) == 6


def test_score_tracks_real_byte_limit_for_each_arm_and_each_step():
    from lecture_questions import SavedReply, score_replies

    from pjt03.editorial.paper_pilot import DAILY_LIMITS

    t = trial("paper-a")
    prompt, data = t.request()
    room = (
        DAILY_LIMITS["question"][0]
        - len(prompt.encode())
        - len(data)
        - 512
        - len(b'{"type":"json_object"}')
    )
    t = replace(t, draft=replace(t.draft, detail=t.draft.detail + "x" * room))
    q = stub(t)
    q["situation"] += "候補ごとの指標を仮定する。" * 8
    raw = json.dumps(q)
    key = ("paper-a", 1, "candidate")
    base = ("paper-a", 1, "baseline")
    drafts = {key[:2]: t.draft}
    first = SavedReply(t.reply_key(), raw)
    a = t.assess(raw)
    assert not (a.normal_hold or a.pair_hold)
    with pytest.raises(Hold, match="INPUT_TOO_LARGE"):
        t.request(a)
    other = replace(t, arm="baseline")
    other.request(other.assess(raw))
    rows = score_replies(drafts, {key: (first, None)}, banned=())
    assert rows[key]["a"] == rows[key]["change"] == "OK"
    assert rows[key]["b"] == "INPUT_TOO_LARGE" and rows[base]["a"] == "UNRUN"
    with pytest.raises(Hold, match="PAIR_MISMATCH"):
        score_replies(drafts, {key: (first, first)}, banned=())
    drafts[key[:2]] = replace(t.draft, detail=t.draft.detail + "x")
    rows = score_replies(drafts, {}, banned=())
    assert rows[key]["a"] == "INPUT_TOO_LARGE" and rows[base]["a"] == "UNRUN"
    with pytest.raises(Hold, match="PAIR_MISMATCH"):
        score_replies(drafts, {key: (first, None)}, banned=())


@pytest.mark.parametrize(
    "name, sentence",
    [
        ("record-a", "各回の出力は100トークンに固定する。"),
        ("record-a", "出力は100トークン。"),
        ("release-a", "型の不一致を防ぐことを最優先する。"),
        ("release-a", "台帳との不一致を検知することが必須だ。"),
        ("paper-a", "案ごとの上限は24MB。"),
        ("paper-a", "48MBを超える案は採用できない。"),
        ("paper-a", "採用案は48MBまでとする。"),
        ("paper-a", "48MB超過の案は除く。"),
        ("bulletin-a", "4件未満の方式は採用しない。"),
        ("bulletin-a", "どの方式でも4件以上を求める。"),
    ],
)
def test_cannot_repeat_constraint_outside_replaced_sentence(name, sentence):
    t = trial(name)
    raw = stub(t)
    raw["situation"] += sentence
    a = t.assess(json.dumps(raw))
    assert not a.normal_hold and a.pair_hold == "PAIR_REVIEW"
    with pytest.raises(Hold, match="PAIR_MISMATCH"):
        t.request(a)


@pytest.mark.parametrize(
    "ending",
    [
        "ではない場合",
        "でない場合",
        "以外のとき",
        "を除く",
        "ではなく短文で足りる場合",
        "の場合以外",
    ],
)
def test_negated_target_is_not_an_alternative(ending):
    t = trial()
    raw = stub(t)
    raw["conditions"][2] = SETTINGS["record-a"][1] + ending
    assert t.assess(json.dumps(raw)).pair_hold == "PAIR_CONDITION"


def test_target_must_be_the_one_affirmative_setting():
    t = trial()
    raw = stub(t)
    target = SETTINGS["record-a"][1]
    for condition in (target, target + "の場合", target + "の場合。"):
        raw["conditions"][2] = condition
        a = t.assess(json.dumps(raw))
        assert not (a.normal_hold or a.pair_hold)
    raw["conditions"][2] = "他の条件も変えて" + target + "の場合"
    assert t.assess(json.dumps(raw)).pair_hold == "PAIR_CONDITION"
