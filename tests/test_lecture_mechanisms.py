"""Offline wiring tests. Synthetic judge replies test enforcement, not model accuracy."""

import json
from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest
from lecture_cases import CASES, CONTROLS

from pjt03.common.config import Hold
from pjt03.editorial import claims, mechanisms, paper_pilot
from pjt03.editorial.selection import LECTURES, ROOT, TOPICS
from pjt03.operations import correction_worker

GRANTS = ("fixture",)


def check_fields(sel, draft):
    return dict(
        reference=claims.reference(sel, draft, GRANTS),
        criteria=claims.criteria(sel, draft),
        sentences=claims.sentences(draft),
    )


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.name)
def test_article_and_judge_share_one_mechanism(case):
    sel = case.selection()
    before, old = case.request()
    prompt, raw = case.request(lesson_trial=sel)
    payload = json.loads(raw)
    entry = payload.pop("lecture_mechanism")
    assert payload == json.loads(old)
    assert entry == mechanisms.lookup(sel)
    assert (entry["topic"], entry["lecture"]) == (case.topic, case.lecture)
    assert "lecture_mechanism" in prompt and "lecture_mechanism" not in before
    assert "〜か。" in prompt and "両方合わせて150字" not in prompt
    if case.name.startswith("record"):
        assert "5項目だけ" in prompt and case.short
    if case.name.startswith("bulletin"):
        assert ("速報。" in prompt) == case.short
        assert "basis" in prompt
    fields = check_fields(sel, case.sample(case.reverse))
    check, data = case.request("check", lesson_trial=sel, **fields)
    assert "飛躍" in check and "成立条件" in check
    for term in ("kind=inference", "kind=fact", "Aの札", "must_not_claim"):
        assert term in mechanisms.guide("check") and term in check
    decoded = json.loads(data)
    assert decoded.pop("lecture_mechanism") == entry
    assert decoded["reference"] == mechanisms.bind(fields["reference"], entry)
    assert decoded["reference"] != fields["reference"]
    decoded["reference"] = fields["reference"]
    assert decoded == json.loads(case.request("check", **fields)[1])
    assert case.request() == (before, old)


@pytest.mark.parametrize("case", CASES[:6], ids=lambda c: c.name)
def test_repair_and_rewrite(case):
    sel = case.selection()
    entry = mechanisms.lookup(sel)
    prior = asdict(case.sample("仮の解説。"))
    repair = dict(previous=prior, feedback=dict(reason="INVALID_INFERENCE"))
    for key in ("repair_request", "revision_request"):
        p, d = case.request(lesson_trial=sel, **{key: repair})
        assert json.loads(d)["lecture_mechanism"] == entry
        assert "考察として残す" in p


@pytest.mark.parametrize("case", CASES[2:], ids=lambda c: c.name)
def test_proposal(case):
    sel = case.selection()
    entry = mechanisms.lookup(sel)
    prior = asdict(case.sample("仮の解説。"))
    sender = SimpleNamespace(request=lambda event, stage, fields: case.request())
    fields = dict(selection=claims.selection_data(sel), correction=dict(original=prior, targets=[]))
    p, d = correction_worker.model_input(sender, sel.event, fields, lesson_trial=sel)
    assert "考察として残す" in p
    for term in ("出典ではない", "fact_indices", "holds_when", "must_not_claim"):
        assert term in mechanisms.guide("revision") and term in p
    assert json.loads(d)["lecture_mechanism"] == entry
    assert "lecture_mechanism" not in fields
    wrong = dict(fields, selection=dict(fields["selection"], topic="K12"))
    with pytest.raises(Hold, match="TOPIC_REVIEW"):
        correction_worker.model_input(sender, sel.event, wrong, lesson_trial=sel)
    oversized = dict(fields, correction=dict(fields["correction"], instruction="あ" * 6000))
    with pytest.raises(Hold, match="INPUT_TOO_LARGE"):
        correction_worker.model_input(sender, sel.event, oversized, lesson_trial=sel)


def test_fallback_and_isolation():
    case = CASES[0]
    sel = case.selection()
    for n, k in ((2, None), (13, None), (8, "K08"), (11, "K11")):
        other = replace(sel, primary=n, topic=k)
        fields = case.options("article") | dict(selection=claims.selection_data(other))
        normal = paper_pilot.inputs(sel.event, "article", **fields)
        assert paper_pilot.inputs(sel.event, "article", lesson_trial=other, **fields) == normal
        assert mechanisms.lookup(other) is None
    with pytest.raises(Hold):
        case.request(lesson_trial=CASES[1].selection())
    with pytest.raises(Hold):
        case.request(lesson_trial=replace(sel, primary=4, topic="K04"))
    with pytest.raises(Hold):
        case.request(lecture_mechanism={})
    for stage, fields in (
        ("select", dict(lectures=LECTURES, topics=TOPICS)),
        ("question", dict(criteria=claims.criteria(sel))),
    ):
        p, d = case.request(stage, **fields)
        assert "lecture_mechanism" not in p and b"lecture_mechanism" not in d
        with pytest.raises(Hold):
            case.request(stage, lesson_trial=sel, **fields)


def test_binding_uses_only_matched_lecture(monkeypatch):
    rows = json.loads((ROOT / "config/mechanisms.json").read_text())
    assert len(CASES) == 8 and len({c.name for c in CASES}) == 8
    a, b = CASES[-2:]
    assert a.topic == b.topic == "K10" and a.lecture != b.lecture
    first, other = a.request(lesson_trial=a.selection()), b.request(lesson_trial=b.selection())
    baseline = a.request()
    sel = a.selection()
    fields = check_fields(sel, a.sample("仮の解説。"))
    _, old = a.request("check", lesson_trial=sel, **fields)
    rows = [
        dict(r, mechanism="別の説明") if r["topic"] == a.topic and r["lecture"] == a.lecture else r
        for r in rows
    ]
    monkeypatch.setattr(mechanisms, "_catalog", lambda: mechanisms.validate(rows))
    assert a.request(lesson_trial=sel) != first
    assert a.request() == baseline and b.request(lesson_trial=b.selection()) == other
    _, new = a.request("check", lesson_trial=sel, **fields)
    assert json.loads(old)["reference"] != json.loads(new)["reference"]
    for row in (
        dict(rows[0], lecture=True),
        dict(rows[0], lecture=13),
        dict(rows[0], lecture=9),
        dict(rows[0], topic="K11"),
        dict(rows[0], source=""),
        dict(rows[0], mechanism=""),
    ):
        with pytest.raises(Hold):
            mechanisms.validate([row])
    with pytest.raises(Hold):
        mechanisms.validate(rows + rows[:1])


ERRORS = [(c, c.reverse, "飛躍", "INVALID_INFERENCE") for c in CASES] + [
    (c, c.missing, "前提不足", "PREMISE_REQUIRED") for c in CASES if c.missing
]


def test_controls_change_only_explanation():
    from pjt03.editorial.checks import generated_article

    for case in CASES:
        good = case.sample(CONTROLS[case.name])
        assert generated_article(asdict(good), case.selection(), ()) == good
        for text in filter(None, (case.reverse, case.missing)):
            assert case.sample(text) == replace(good, explanation=text)
        for trial in ({}, {"lesson_trial": case.selection()}):
            prompt, data = case.request(**trial)
            payload = json.dumps(json.loads(data), ensure_ascii=False)
            for text in (*asdict(good).values(), case.reverse, case.missing):
                if text:
                    assert text not in payload and text not in prompt


def judge_reply(payload, verdict):
    reply = dict(reference=payload["reference"], claims=[])
    for tag, field, _ in payload["sentences"]:
        fact = field in ("title", "summary")
        result = verdict if field == "explanation" else ("一致" if fact else "妥当")
        reply["claims"].append(
            dict(
                tag=tag,
                verdicts=[
                    dict(
                        kind="fact" if fact else "inference",
                        verdict=result,
                        reason="架空の判定",
                        evidence=[s for s, _ in payload["source_data"]["facts"]]
                        if fact
                        else ["A02"],
                    )
                ],
            )
        )
    return reply


@pytest.mark.parametrize("case,text,verdict,reason", ERRORS)
def test_negative_reply_cannot_be_published(case, text, verdict, reason):
    sel = case.selection()
    draft = case.sample(text)
    fields = check_fields(sel, draft)
    _, data = case.request("check", lesson_trial=sel, **fields)
    reply = judge_reply(json.loads(data), verdict)
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        claims.verify_claims(draft, sel, GRANTS, reply)
    with pytest.raises(claims.JudgeHold, match=reason):
        claims.verify_claims(draft, sel, GRANTS, reply, lesson_trial=True)
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        claims.verify_claims(
            draft, sel, GRANTS, dict(reply, reference=fields["reference"]), lesson_trial=True
        )


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.name)
def test_bound_positive_reply_and_answer_hint(case):
    from pjt03.editorial.checks import check_answer_hints

    sel = case.selection()
    draft = case.sample(CONTROLS[case.name])
    _, data = case.request("check", lesson_trial=sel, **check_fields(sel, draft))
    reply = judge_reply(json.loads(data), "妥当")
    proof = claims.verify_claims(draft, sel, GRANTS, reply, lesson_trial=True)
    assert proof.reference == reply["reference"]
    with pytest.raises(Hold, match="ANSWER_HINT"):
        check_answer_hints(draft, draft.explanation, "別の理由。")


@pytest.mark.parametrize("case", [CASES[0], CASES[4]], ids=lambda c: c.name)
def test_repair_uses_same_binding_without_teaching_the_quiz(case):
    sel = case.selection()
    seen = []
    row = {}

    def invoke(event, stage, **args):
        if stage == "question":
            assert "lesson_trial" not in args and "lecture_mechanism" not in args
            seen.append(stage)
            return {}
        phase = args.pop("repair_phase")
        seen.append((stage, phase))
        prompt, data = paper_pilot.inputs(event, stage, **case.options(stage), **args)
        payload = json.loads(data)
        assert payload["lecture_mechanism"] == mechanisms.lookup(sel)
        if stage == "article":
            if phase == "repair":
                assert "考察として残す" in prompt
                assert payload["repair_request"]["feedback"]["category"] == "飛躍"
            return asdict(case.sample(case.reverse if phase == "initial" else CONTROLS[case.name]))
        return judge_reply(payload, "飛躍" if phase == "initial" else "妥当")

    paper_pilot.generate_selected(
        sel,
        row,
        GRANTS[0],
        invoke,
        (),
        product_review=case.name == "release-a",
        auto_repair=True,
        lesson_trial=True,
    )
    assert seen == [
        ("article", "initial"),
        ("check", "initial"),
        ("article", "repair"),
        ("check", "repair"),
        "question",
    ]
    assert row["status"] == "DRAFT"
    if case.name == "release-a":
        assert row["repair_comparison"] == dict(resolved=1, persisting=0, added=0)
    assert row["article"]["explanation"] == CONTROLS[case.name]


def test_trial_verdict_expires_with_check_instruction(monkeypatch):
    case = CASES[0]
    sel = case.selection()
    draft = case.sample(CONTROLS[case.name])
    fields = check_fields(sel, draft)
    baseline = case.request("check", **fields)
    article = case.request(lesson_trial=sel)
    _, raw = case.request("check", lesson_trial=sel, **fields)
    reply = judge_reply(json.loads(raw), "妥当")
    claims.verify_claims(draft, sel, GRANTS, reply, lesson_trial=True)

    guide = mechanisms.guide
    monkeypatch.setattr(
        mechanisms, "guide", lambda name: guide(name) + ("追補" if name == "check" else "")
    )
    assert baseline == case.request("check", **fields)
    assert article == case.request(lesson_trial=sel)
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        claims.verify_claims(draft, sel, GRANTS, reply, lesson_trial=True)


def test_comparison_boundaries():
    case = CASES[0]
    sel = case.selection()
    fields = check_fields(sel, case.sample(case.reverse))
    fields["criteria"] = claims.criteria(CASES[1].selection())
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        case.request("check", lesson_trial=sel, **fields)
    outside = replace(sel.event, stories=(replace(sel.event.lead, url="https://example.org/real"),))
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        paper_pilot.inputs(
            outside,
            "article",
            selection=claims.selection_data(sel),
            lesson_trial=replace(sel, event=outside),
            **case.options("article"),
        )

    large = replace(sel.event, stories=(replace(sel.event.lead, facts=("x" * 4800, "other")),))
    options = case.options("article") | dict(selection=claims.selection_data(sel))
    paper_pilot.inputs(large, "article", **options)
    with pytest.raises(Hold, match="INPUT_TOO_LARGE"):
        paper_pilot.inputs(large, "article", lesson_trial=replace(sel, event=large), **options)
