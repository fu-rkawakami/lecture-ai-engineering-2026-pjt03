"""Check paired requests without invoking any provider."""

import json
from collections import Counter
from dataclasses import asdict

import pytest
from test_bulletin_policy import EDITION, example, reply

from pjt03.common.config import Hold
from pjt03.run_control.costs import HELIUM
from scripts.bulletin_caps import compare_controls, compare_limits, request_plan


def test_caps_only_change_output_limit():
    real, blind = (request_plan(control=c) for c in (False, True))
    assert set(blind) == {"low_check", "high_check"}
    for stage in ("check", "repair_check"):
        assert real["low_" + stage] == (HELIUM, (12288, 8192))
        assert real["high_" + stage] == (HELIUM, (12288, 16384))
    assert real["article"][0].model == "gpt-6.2-sol"
    assert (
        12
        * sum(route.micros(*limits) for group in (real, blind) for route, limits in group.values())
        == 15074928
    )


def test_one_draft_one_audit_two_identical_checks():
    sel, draft = example()
    calls = {}

    def send(label, request):
        assert label not in calls
        calls[label] = request
        data = json.loads(request[1])
        if label == "article":
            return dict(basis=[dict(ref=1, quote=sel.event.lead.facts[1])], draft=asdict(draft))
        if label == "low_check":
            raise Hold("OUTPUT_LIMIT")
        if label == "high_check":
            return reply(data)
        assert label == "initial_audit"
        return dict(
            verdicts=[dict(sentence=s["sentence"], label="supported") for s in data["sentences"]]
        )

    result = compare_limits(sel, "test", (), EDITION, send)
    assert set(calls) == {"article", "low_check", "high_check", "initial_audit"}
    assert calls["low_check"] == calls["high_check"]
    assert result["low"]["final"] == "OUTPUT_LIMIT"
    assert result["high"]["final"] == "REVIEW_REQUIRED"
    assert result["high"]["last"] == result["low"]["last"]
    assert draft.title not in str(result)
    calls.clear()
    blind = compare_controls(sel, draft, "test", EDITION, send)
    assert blind["low"]["invalid"] and blind["high"]["reason"] == "REVIEW_REQUIRED"
    assert calls["low_check"] == calls["high_check"]


def test_no_second_attempt_on_shared_failure():
    sel, _ = example()
    calls = Counter()

    def send(label, request):
        calls[label] += 1
        raise RuntimeError("unknown")

    with pytest.raises(RuntimeError, match="unknown"):
        compare_limits(sel, "test", (), EDITION, send)
    assert calls == {"article": 1}


def test_errors_and_shared_selection_are_counted_only_once():
    from scripts.bulletin_cap_metrics import summarize
    from scripts.bulletin_metrics import PASS, _truth

    def meter(label, output=1000):
        route, (_, cap) = request_plan(control=False)[label]
        return dict(
            inputs=1000,
            thinking=output - 100,
            visible=100,
            cap=cap,
            micros=route.micros(1000, output),
        )

    rows = [
        dict(slot=i, status="ok", steps=dict(select=meter("select")), result="EXCLUDED")
        for i in range(12)
    ]
    pair = dict(low_check=meter("low_check"), high_check=meter("high_check"))
    for i, (wrong, change) in enumerate(_truth()):
        valid = dict(reason=PASS)
        corrected = (
            dict(reason="CONTRADICTION", field=change[0], sentence=change[1]) if wrong else valid
        )
        rows.append(
            dict(
                slot=i + 12, status="ok", steps=pair.copy(), result=dict(low=valid, high=corrected)
            )
        )

    flags = {"flags": [["title", "supported"]]}
    rows[0]["result"] = dict(
        low=dict(initial="OUTPUT_LIMIT", final="OUTPUT_LIMIT", first=flags, last=flags),
        high=dict(initial=PASS, final=PASS, first=flags, last=flags),
    )
    steps = rows[0]["steps"]
    steps.update(
        article=meter("article"),
        initial_audit=meter("initial_audit"),
        low_check=meter("low_check", 8192),
        high_check=meter("high_check", 9000),
    )
    result = summarize(rows)
    assert result["paired"] == result["gained"] == 1
    assert result["high"]["above_8192"] == result["low"]["at_limit"] == 1
    assert result["high"]["at_limit"] == 0
    assert result["after_limit"] == {PASS: 1}
    assert result["high"]["audited_pass"]["clean"] == 1
    assert result["low"]["controls"]["miss"] == 6
    assert result["high"]["controls"]["detected"] == 6
    assert (
        result["estimates"]["high"]["openai"]
        == result["estimates"]["low"]["openai"]
        == 12 * 600 + 12000
    )
    assert result["total"]["openai"] == 12 * 600 + 12000 + 600
    steps["high_check"]["cap"] = 8192
    with pytest.raises(ValueError, match="receipt"):
        summarize(rows)
    del steps["high_check"]
    with pytest.raises(ValueError, match="unpaired"):
        summarize(rows)
