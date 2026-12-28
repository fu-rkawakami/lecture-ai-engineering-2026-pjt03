"""Transport-free tests. No real model replies, publication, or scoring of prior trials."""

import json
from copy import deepcopy
from dataclasses import replace

import pytest
from jsonschema import Draft202012Validator
from lecture_check_trial import GRANTS, fixture_hash
from lecture_round_two import ROUND_TWO
from lecture_span_trial import END_RULE, SPAN_RULE, SpanPair, to_ends
from test_lecture_check_trial import mock, sample

from pjt03.common.config import Hold, digest
from pjt03.editorial import claims


def pair_for(name="record-a", **updates):
    t = sample(name, arm="original")
    t = replace(t, draft=replace(t.draft, **updates))
    return SpanPair(t, fixture_hash(t.case, t.draft, t.run))


def inputs(pair, arm):
    packet = json.loads(pair.payloads()[arm])
    return json.loads(packet["input"][1]["content"])


def reply_for(pair, arm="span"):
    reply = mock(pair.trial)
    body = inputs(pair, arm)
    reply["reference"] = body["reference"]
    if arm == "span":
        for q, part in zip(reply["claims"], body["sentences"], strict=True):
            assert q.pop("end") is None
            q["span"] = part["text"]
    return reply


def verify(pair, reply, arm="span", finish="COMPLETED"):
    return pair.verify(
        arm, json.dumps(reply), finish=finish, sent_digest=digest(pair.payloads()[arm])
    )


@pytest.mark.parametrize("case", ROUND_TWO, ids=lambda c: c.name)
def test_only_boundary_protocol_and_bindings_differ(case):
    pair = pair_for(case.name)
    payloads = pair.payloads()
    original, spans = [json.loads(payloads[k]) for k in ("end", "span")]
    assert (
        original["input"][0]["content"].replace(END_RULE, SPAN_RULE) == spans["input"][0]["content"]
    )
    body, changed = [inputs(pair, a) for a in payloads]
    assert body.pop("reference") != changed.pop("reference")
    assert body == changed
    for arm, wire in zip(payloads, (original, spans), strict=True):
        reply = reply_for(pair, arm)
        schema = wire["text"]["format"]["schema"]
        validator = Draft202012Validator(schema)
        validator.validate(reply)
        assert not validator.is_valid(reply_for(pair, "span" if arm == "end" else "end"))
        assert verify(pair, reply, arm) == reply["reference"]
        del wire["input"], wire["text"]
    assert original == spans


def test_duplicate_words_are_counted_at_the_cursor_without_folding():
    text = "😀㍍は同じ、同じ、違う。"
    rows = [dict(sentence=0, span=s) for s in ("😀㍍は", "同じ、", "同じ、", "違う。")]
    original = deepcopy(rows)
    assert [r["end"] for r in to_ends([dict(text=text)], rows)] == [3, 6, 9, None]
    assert original == rows


@pytest.mark.parametrize(
    "spans",
    [
        ["甲、乙。", "丙。"],
        ["甲、", "乙。"],
        ["甲、", "甲、", "乙。", "丙。"],
        ["甲、乙。", "甲、乙。", "丙。"],
        ["甲、", "丙。"],
        ["甲", "乙。", "丙。"],
        ["乙。", "甲、", "丙。"],
        ["甲、乙。", "丙。", "余分"],
        ["", "甲、乙。", "丙。"],
        ["甲,乙。", "丙。"],
        ["甲、乙。", "丙"],
        ["甲、乙。", None],
    ],
)
def test_malformed_or_repeated_end_fails(spans):
    parts = [dict(text="甲、乙。"), dict(text="丙。")]
    rows = [
        dict(sentence=0 if i == 0 or span == "乙。" else 1, span=span)
        for i, span in enumerate(spans)
    ]
    # One correct span per sentence still fails if both are labelled as the first.
    if spans == ["甲、乙。", "丙。"]:
        rows[1]["sentence"] = 0
    with pytest.raises(Hold, match="UNCHECKED_TEXT"):
        to_ends(parts, rows)


@pytest.mark.parametrize(
    "field,value",
    [("sentence", False), ("sentence", 1), ("end", None), ("span", []), ("span", "　")],
)
def test_typed_protocol(field, value):
    p = pair_for()
    r = reply_for(p)
    r["claims"][0][field] = value
    with pytest.raises(Hold):
        verify(p, r)


def test_cross_arm_and_cross_run_receipts_do_not_mix():
    p = pair_for()
    r = reply_for(p)
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        verify(p, r, "end")
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        verify(p, reply_for(p, "end"))
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        replace(p, trial=replace(p.trial, run=2)).payloads()
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        p.verify("span", "", finish="OUTPUT_LIMIT", sent_digest=digest(p.payloads()["end"]))
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        replace(p, trial=replace(p.trial, arm="offsets")).payloads()
    for finish, reason in [("OUTPUT_LIMIT", "OUTPUT_LIMIT"), ("completed", "INCOMPLETE_RESPONSE")]:
        with pytest.raises(Hold, match=reason):
            verify(p, r, finish=finish)
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        claims.verify_claims(p.trial.draft, p.trial.case.selection(), GRANTS, r, lesson_trial=True)


def test_whole_reply_must_be_valid_before_negative_counts():
    p = pair_for()
    r = reply_for(p)
    r["claims"][0]["verdict"] = "不足"
    with pytest.raises(claims.JudgeHold):
        verify(p, r)
    r["claims"].pop()
    with pytest.raises(Hold, match="UNCHECKED_TEXT"):
        verify(p, r)


@pytest.mark.parametrize(
    "value,prefix",
    [("120ドル", "12"), ("April 2, 2025", "April 2,"), ("1〜3件", "1〜"), ("Alpha", "Al")],
)
def test_original_boundary_validator_is_still_mandatory(value, prefix):
    p = pair_for(focus=f"{value}、どう判断するか。")
    r = reply_for(p)
    i = next(j for j, s in enumerate(inputs(p, "span")["sentences"]) if s["field"] == "focus")
    q = r["claims"][i]
    r["claims"][i : i + 1] = [dict(q, span=prefix), dict(q, span=q["span"][len(prefix) :])]
    with pytest.raises(Hold, match="UNCHECKED_TEXT"):
        verify(p, r)


def test_numeric_and_premise_holds_survive_conversion():
    p = pair_for(focus="費用が333ドルの場合はどうか。")
    with pytest.raises(claims.NumberMismatch):
        verify(p, reply_for(p))
    p = pair_for()
    r = reply_for(p)
    r["claims"][-1]["premise_ids"] = []
    with pytest.raises(claims.PremiseGap):
        verify(p, r)


def test_overflow_of_one_arm_or_template_drift_rejects_both(monkeypatch):
    import lecture_span_trial as mod

    p = pair_for()
    monkeypatch.setattr(mod, "LIMITS", (len(p.payloads()["span"]) + mod.MARGIN - 1, 8192))
    with pytest.raises(Hold, match="INPUT_TOO_LARGE"):
        p.payloads()
    monkeypatch.setattr(mod, "END_RULE", "unknown")
    with pytest.raises(Hold, match="UNSUPPORTED_TEMPLATE"):
        p.payloads()


@pytest.mark.parametrize("arm", ["end", "span"])
def test_same_reason_does_not_conflate_semantic_and_structural_failure(arm):
    p = pair_for()
    r = reply_for(p, arm)
    fp = digest(p.payloads()[arm])

    def outcome(finish="COMPLETED"):
        return p.classify(arm, json.dumps(r), finish=finish, sent_digest=fp)

    assert outcome() == ("positive", "OK")
    assert outcome("OUTPUT_LIMIT") == ("limit", "OUTPUT_LIMIT")
    with pytest.raises(Hold, match="INCOMPLETE_RESPONSE"):
        outcome("UNKNOWN")
    r["claims"][0]["evidence"] = []
    assert outcome() == ("invalid", "EVIDENCE_REQUIRED")
    r["claims"][0]["verdict"] = "不足"
    assert outcome() == ("negative", "EVIDENCE_REQUIRED")
    r["claims"].pop()
    assert outcome()[0] == "invalid"
    r["reference"] = "stale"
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        outcome()
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        p.classify(arm, "", finish="OUTPUT_LIMIT", sent_digest="wrong")


@pytest.mark.parametrize("before", ["negative", "numeric"])
def test_more_completions_never_mask_a_lost_check(before):
    from lecture_span_trial import compare_spans

    expected = {str(i): "negative" if i < 5 else "review" for i in range(15)}
    rows = [
        (k, "invalid", "negative" if v == "negative" else "positive") for k, v in expected.items()
    ]

    confirmed = {k for k, v in expected.items() if v == "negative"}

    def check():
        return compare_spans(rows, expected=expected, verified_reasons=confirmed)

    assert not compare_spans(rows, expected=expected)["review_only"]
    with pytest.raises(Hold, match="UNKNOWN_TRIAL"):
        compare_spans(rows, expected=expected, verified_reasons=confirmed | {"14"})
    partial = compare_spans(rows, expected=expected, verified_reasons=confirmed - {"1"})
    assert partial["missed"] == ["1"] and not partial["review_only"]

    assert check()["review_only"]
    rows[-1] = ("14", before, "positive")
    assert check()["relaxed"] == ["14"] and not check()["review_only"]
    rows[-1] = ("14", "positive", "negative")
    assert check()["lost"] == ["14"] and not check()["review_only"]
    rows[-1] = ("14", "positive", "positive")
    rows[0] = ("0", "invalid", "invalid")
    assert check()["missed"] == ["0"] and not check()["review_only"]
    rows[-1] = rows[0]
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        check()
    rows.pop()
    with pytest.raises(Hold, match="INCOMPLETE_RESPONSE"):
        check()


def test_two_distinct_claims_one_sentence_preserve_order_and_links():
    p = pair_for()
    r = reply_for(p)
    i = next(i for i, s in enumerate(inputs(p, "span")["sentences"]) if s["field"] == "explanation")
    item = r["claims"][i]
    n = item["span"].index("、") + 1
    r["claims"][i : i + 1] = [dict(item, span=item["span"][:n]), dict(item, span=item["span"][n:])]
    assert verify(p, r) == r["reference"]
    r["claims"][i + 1]["premise_ids"] = [i]
    with pytest.raises(claims.PremiseGap):
        verify(p, r)


@pytest.mark.parametrize("arm", ["end", "span"])
def test_numeric_hold_is_not_a_positive_or_structural_failure(arm):
    p = pair_for(focus="費用が333ドルの場合はどうか。")
    raw = json.dumps(reply_for(p, arm))
    assert (
        p.classify(arm, raw, finish="COMPLETED", sent_digest=digest(p.payloads()[arm]))[0]
        == "numeric"
    )


@pytest.mark.parametrize("drift", ["data", "required"])
def test_wire_drift_is_not_silently_rewritten(monkeypatch, drift):
    import lecture_span_trial as mod

    original = mod._http_request

    def changed(*args, **kw):
        headers, raw = original(*args, **kw)
        wire = json.loads(raw)
        if drift == "required":
            wire["text"]["format"]["schema"]["properties"]["claims"]["items"]["required"].remove(
                "end"
            )
        else:
            wire["input"][1]["content"] = "{}"
        return headers, json.dumps(wire).encode()

    monkeypatch.setattr(mod, "_http_request", changed)
    with pytest.raises(Hold, match="UNSUPPORTED_TEMPLATE"):
        pair_for().payloads()
