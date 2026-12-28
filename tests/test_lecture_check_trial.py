"""No network or inference. Exercise binding and negative cases, never score the model."""

import json
from dataclasses import asdict, replace

import pytest
from lecture_check_trial import ARMS, GRANTS, CheckTrial, end_notes, fixture_hash, prepare_pair
from lecture_round_two import ROUND_TWO
from test_lecture_mechanisms import check_fields
from test_lecture_mechanisms import judge_reply as short_reply

from pjt03.common.config import Hold
from pjt03.editorial import checks, claims


def sample(name="record-a", arm="offsets"):
    case = next(c for c in ROUND_TWO if c.name == name)
    draft = case.sample("判定条件を比較し、使う場面を考える。")
    if not case.short:
        draft = checks.DetailedArticle(
            **asdict(draft),
            detail="検索対象を絞る前と後で必要な文書の数を比べ、選択した部署の文書だけを調べる場合に対象外となる文書を確認した。",
            example="仮に備品の手続きを調べるとする。",
            significance="必要な資料が除かれる場合を区別したい。",
        )
    return CheckTrial(case, draft, arm, 1)


def mock(trial):
    data = json.loads(trial.request()[1])
    reply = short_reply(data, "妥当")
    for item, part in zip(reply["claims"], data["sentences"], strict=True):
        if part["field"] == "detail":
            item.update(kind="fact", verdict="一致", evidence=[1], premise_ids=[])
    return reply


@pytest.mark.parametrize(
    "text,ends",
    [
        ("😀㍍、Ａ、Ｂ。", [3, 5]),
        ("二件を採用し一件を却下した。", []),
        ("1,200ドル、別途。", [8]),
        ("１，２００ドル、別途。", [8]),
        ("April 2, 2025、更新。", [14]),
        ("範囲は1〜3、個別に判定。", [7]),
        ("文末、。", []),
        ("あ、　", []),
        ("あ、」\n", []),
        ("あ、、い。", [2]),
    ],
)
def test_offsets_count_original_code_points(text, ends):
    assert end_notes(text) == [len(text), ends]


@pytest.mark.parametrize("case", ROUND_TWO, ids=lambda case: case.name)
def test_same_body_across_arms_with_independent_references(case):
    t = sample(case.name)
    sel = case.selection()
    prompt, data = case.request("check", lesson_trial=sel, **check_fields(sel, t.draft))
    standard = json.loads(data)
    original = standard.pop("reference")
    refs = {original}
    for arm in ARMS:
        v = replace(t, arm=arm)
        instruction, raw = v.request()
        value = json.loads(raw)
        refs.add(value.pop("reference"))
        if arm != "original":
            assert value.pop("end_notes") == [end_notes(s["text"]) for s in standard["sentences"]]
            assert "候補がなくても" in instruction
        else:
            assert instruction == prompt
        assert value == standard
    assert len(refs) == 3


def test_foreign_or_unfinished_replies_never_count():
    t = sample()
    reply = mock(t)
    raw = json.dumps(reply)
    assert t.verify(raw, finish="COMPLETED") == reply["reference"]
    for other in (
        replace(t, arm="original"),
        replace(t, run=2),
        replace(t, draft=replace(t.draft, focus="別の条件か。")),
    ):
        with pytest.raises(Hold, match="REVISION_MISMATCH"):
            other.verify(raw, finish="COMPLETED")
        with pytest.raises(Hold, match="REVISION_MISMATCH"):
            t.verify(json.dumps(mock(other)), finish="COMPLETED")
    with pytest.raises(Hold, match="INCOMPLETE_RESPONSE"):
        t.verify(raw, finish="OUTPUT_LIMIT")
    sel = t.case.selection()
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        claims.verify_claims(t.draft, sel, GRANTS, reply, lesson_trial=True)
    _, data = t.case.request("check", lesson_trial=sel, **check_fields(sel, t.draft))
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        t.verify(json.dumps(short_reply(json.loads(data), "妥当")), finish="COMPLETED")


def test_hints_do_not_fix_bad_offsets_or_excuse_a_wrong_conclusion():
    t = sample()
    for arm in ARMS:
        v = replace(t, arm=arm)
        bad = mock(v)
        bad["claims"][1]["end"] = len(t.draft.summary) + 1
        with pytest.raises(Hold, match="BAD_REFERENCE"):
            v.verify(json.dumps(bad), finish="COMPLETED")
        with pytest.raises(Hold, match="INVALID_INFERENCE"):
            v.verify(
                json.dumps(short_reply(json.loads(v.request()[1]), "飛躍")), finish="COMPLETED"
            )


@pytest.mark.parametrize("name", ["paper-b", "bulletin-a"])
def test_detail_anchor_is_only_allowed_for_bulletins(name):
    t = sample(name)
    data = json.loads(t.request()[1])
    reply = mock(t)
    ref = next(i for i, s in enumerate(data["sentences"]) if s["field"] == "detail")
    reply["claims"][-1]["premise_ids"] = [ref]
    if name == "paper-b":
        with pytest.raises(Hold, match="PREMISE_REQUIRED"):
            t.verify(json.dumps(reply), finish="COMPLETED")
    else:
        assert t.verify(json.dumps(reply), finish="COMPLETED")


def test_option_change_or_overflow_stops_the_trial(monkeypatch):
    import lecture_check_trial as m

    t = sample()
    raw = json.dumps(mock(t))
    monkeypatch.setattr(m, "OFFSETS", m.OFFSETS + "補足。")
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        t.verify(raw, finish="COMPLETED")
    monkeypatch.setattr(m, "OFFSETS", "照合" * 3000)
    with pytest.raises(Hold, match="INPUT_TOO_LARGE"):
        t.request()


def test_fixed_pair_is_all_or_nothing(monkeypatch):
    import lecture_check_trial as m

    t = sample()
    expected = fixture_hash(t.case, t.draft, t.run)
    both = prepare_pair(t.case, t.draft, 1, expected=expected)
    assert set(both) == set(ARMS)
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        prepare_pair(t.case, t.draft, 2, expected=expected)
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        prepare_pair(t.case, replace(t.draft, focus="別の条件か。"), 1, expected=expected)
    monkeypatch.setattr(m, "OFFSETS", "照合" * 3000)
    with pytest.raises(Hold, match="INPUT_TOO_LARGE"):
        prepare_pair(t.case, t.draft, 1, expected=expected)


def test_verdict_requires_complete_coverage():
    t = sample()
    reply = mock(t)
    assert t.classify(json.dumps(reply), sent_reference=reply["reference"], finish="COMPLETED") == (
        "positive",
        "OK",
    )
    assert t.classify(
        json.dumps(reply), sent_reference=reply["reference"], finish="OUTPUT_LIMIT"
    ) == ("limit", "OUTPUT_LIMIT")
    reply["claims"][-1].update(premise_ids=[])
    assert t.classify(json.dumps(reply), sent_reference=reply["reference"], finish="COMPLETED") == (
        "invalid",
        "MISSING_PREMISE",
    )
    reply["claims"][-1].update(verdict="前提不足")
    assert t.classify(json.dumps(reply), sent_reference=reply["reference"], finish="COMPLETED") == (
        "negative",
        "PREMISE_REQUIRED",
    )
    reply["claims"][0].update(verdict="矛盾")
    reply["claims"].pop()
    assert (
        t.classify(json.dumps(reply), sent_reference=reply["reference"], finish="COMPLETED")[0]
        == "invalid"
    )


@pytest.mark.parametrize("case", ROUND_TWO, ids=lambda c: c.name)
def test_all_offsets_preserve_sentence_text(case):
    t = sample(case.name)
    value = json.loads(t.request()[1])
    reply = mock(t)
    split = []
    for item, (_, ends) in zip(reply["claims"], value["end_notes"], strict=True):
        for end in [*ends, None]:
            split.append(dict(item, end=end))
    assert len(split) > len(reply["claims"])
    reply["claims"] = split
    for claim in split:
        if claim["kind"] == "inference":
            claim["premise_ids"] = [
                next(
                    i
                    for i, c in enumerate(split)
                    if value["sentences"][c["sentence"]]["field"] == "summary"
                )
            ]
    assert t.verify(json.dumps(reply), finish="COMPLETED") == value["reference"]


@pytest.mark.parametrize("arm", ARMS)
def test_unsupported_quantity_remains_a_machine_hold(arm):
    t = sample(arm=arm)
    t = replace(t, draft=replace(t.draft, focus="費用が333ドルの場合はどうか。"))
    assert t.classify(
        json.dumps(mock(t)), sent_reference=mock(t)["reference"], finish="COMPLETED"
    ) == ("numeric", "NUMBER_MISMATCH")


@pytest.mark.parametrize("fields", [dict(arm="other"), dict(run=True), dict(run=3)])
def test_unregistered_condition_is_rejected(fields):
    with pytest.raises(Hold, match="UNKNOWN_TRIAL" if "run" in fields else "PURPOSE_DENIED"):
        replace(sample(), **fields).request()


def test_no_text_still_requires_a_registered_matching_receipt():
    t = sample()
    sent = mock(t)["reference"]
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        replace(t, arm="unknown").classify("", finish="OUTPUT_LIMIT", sent_reference=sent)
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        replace(t, arm="original").classify("", finish="OUTPUT_LIMIT", sent_reference=sent)


@pytest.mark.parametrize("finish", ["completed", "UNKNOWN", "FILTERED", "INCOMPLETE", "", None])
def test_transport_failures_do_not_score_as_format_defects(finish):
    t = sample()
    with pytest.raises(Hold, match="INCOMPLETE_RESPONSE"):
        t.classify("", finish=finish, sent_reference=mock(t)["reference"])


def test_empty_completed_body_and_wrong_response_slot_are_distinct():
    t = sample()
    sent = mock(t)["reference"]
    assert t.classify("", finish="COMPLETED", sent_reference=sent) == ("invalid", "INVALID_OUTPUT")
    other = mock(replace(t, arm="original"))
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        t.classify(json.dumps(other), finish="COMPLETED", sent_reference=sent)


@pytest.mark.parametrize(
    ("verdict", "reason"),
    [("矛盾", "CONTRADICTION"), ("不足", "EVIDENCE_REQUIRED"), ("飛躍", "INVALID_INFERENCE")],
)
def test_negative_verdict_requires_valid_references(verdict, reason):
    t = sample()
    r = mock(t)
    r["claims"][-1 if verdict == "飛躍" else 0]["verdict"] = verdict
    assert t.classify(json.dumps(r), finish="COMPLETED", sent_reference=r["reference"]) == (
        "negative",
        reason,
    )


def test_continuation_uses_complete_pairs_and_preserves_baseline_passes():
    from lecture_check_trial import compare_pairs

    expected = [str(i) for i in range(15)]
    rows = [(k, "positive", "positive") for k in expected]

    def compare():
        return compare_pairs(rows, expected=expected)

    assert not compare()["retain"]
    rows[0] = ("0", "limit", "invalid")
    assert not compare()["retain"]
    rows[0] = ("0", "limit", "negative")
    assert compare() == dict(gain=1, loss=0, regress=0, retain=True)
    rows[1] = ("1", "positive", "numeric")
    assert compare() == dict(gain=1, loss=0, regress=1, retain=False)
    rows[1] = ("1", "negative", "limit")
    assert compare() == dict(gain=1, loss=1, regress=0, retain=False)
    rows[1] = ("1", "unknown", "positive")
    with pytest.raises(Hold, match="INCOMPLETE_RESPONSE"):
        compare()
    rows[1] = rows[0]
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        compare()
    rows.pop(1)
    with pytest.raises(Hold, match="INCOMPLETE_RESPONSE"):
        compare()


def test_trial_matches_paper_limits_and_exact_input_boundary(monkeypatch):
    import lecture_check_trial as m

    from pjt03.common.config import OperationsLedger
    from pjt03.daily.calls import PAPER_CHECK_EDITION, paper_check_cap
    from pjt03.editorial.paper_pilot import DAILY_LIMITS

    assert m.LIMITS == (
        DAILY_LIMITS["check"][0],
        paper_check_cap(OperationsLedger("early"), PAPER_CHECK_EDITION),
    )
    assert m.MARGIN == 512
    t = sample()
    first = mock(t)["reference"]
    monkeypatch.setattr(m, "_http_request", lambda *args, **kwargs: (None, bytes(12288 - 512)))
    assert first == mock(t)["reference"]
    monkeypatch.setattr(m, "LIMITS", (12287, 8192))
    with pytest.raises(Hold, match="INPUT_TOO_LARGE"):
        t.request()
    monkeypatch.setattr(m, "LIMITS", (12289, 8192))
    assert first != mock(t)["reference"]
    monkeypatch.setattr(m, "LIMITS", (12288, 8192))
    monkeypatch.setattr(m, "LUNA", replace(m.LUNA, effort="medium"))
    assert first != mock(t)["reference"]


def test_trial_rejects_wrong_format_and_unbound_topics(monkeypatch):
    import lecture_check_trial as m

    t = sample()
    for draft, reason in ((None, "NO_DRAFT"), (sample("paper-a").draft, "ARTICLE_FORMAT")):
        with pytest.raises(Hold, match=reason):
            replace(t, draft=draft).request()
    monkeypatch.setattr(m.checks, "article", lambda *args: None)
    with pytest.raises(Hold, match="INVALID_OUTPUT"):
        t.request()
    monkeypatch.setattr(m.mechanisms, "lookup", lambda sel: None)
    with pytest.raises(Hold, match="TOPIC_REVIEW"):
        t.request()


@pytest.mark.parametrize("value", ["1,200ドル", "April 2, 2025", "1〜3件"])
def test_numeric_boundaries_survive_full_verification(value):
    t = sample()
    t = replace(t, draft=replace(t.draft, focus=f"{value}、どう判断するか。"))
    reply = mock(t)
    data = json.loads(t.request()[1])
    i = next(i for i, x in enumerate(data["sentences"]) if x["field"] == "focus")
    ends = data["end_notes"][i][1]
    assert ends == [len(value) + 1]
    claim = reply["claims"][i]
    reply["claims"].insert(i, dict(claim, end=ends[0]))
    # A declared overreach is reached only after all spans are structurally accepted.
    reply["claims"][i]["verdict"] = "飛躍"
    with pytest.raises(claims.JudgeHold, match="INVALID_INFERENCE"):
        t.verify(json.dumps(reply), finish="COMPLETED")
