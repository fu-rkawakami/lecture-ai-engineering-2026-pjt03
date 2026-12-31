"""Only synthetic chart records and injected model replies. No production grants."""

import json
from dataclasses import replace
from datetime import timedelta

import pytest
from judge_reply import untagged
from test_discovery_briefs import OBSERVED, SCHEDULED, _case

from pjt03.common.config import Hold
from pjt03.discovery.brief_review import trial
from pjt03.discovery.briefs import CURVE, LICENSE
from pjt03.editorial.selection import ROOT


@pytest.fixture
def example():
    data, decision, binding = _case()
    sample = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_text())[0]
    note = " ".join(sample["facts"])
    data["releases"][0].update(lab="Kairo Lab", model="Kairo Search 3", note=note + " EXCLUDED")
    decision = replace(
        decision,
        issuer="Kairo Lab",
        model="Kairo Search 3",
        release="3",
        change_span=(0, len(note)),
    )
    stages = []

    def answer(stage, prompt, payload):
        stages.append(stage)
        request = json.loads(payload)
        info = request["source_data"]
        assert info["kind"] == "公開記録" and info["publisher"] == "The Durability Curve"
        assert info["vendor"] == "Kairo Lab"
        assert b"EXCLUDED" not in payload and b"boreal.invalid" not in payload
        assert "一般提供" in prompt
        assert "更新日 2026-12-18" in untagged(request)["facts"]
        assert "Kairo Search 3" in untagged(request)["facts"]
        result = sample["responses"][stage]
        return dict(result, reference=request["reference"]) if stage == "check" else result

    return [data, decision, binding, OBSERVED], answer, stages


def run(state, answer):
    return trial(lambda: tuple(state), answer, observed_at=OBSERVED, scheduled_at=SCHEDULED)


def test_record_to_review_only(example):
    state, answer, stages = example
    result = run(state, answer)
    assert result["result"]["status"] == "DRAFT", result["result"].get("reason")
    assert result["trial_only"] and result["result"]["reason"] == "REVIEW_REQUIRED"
    assert stages == ["select", "article", "check", "question"]
    assert result["record_day"] == "2026-12-18" and result["dataset_url"] == CURVE
    assert LICENSE in result["credit"] and "日本語で要約・編集" in result["credit"]
    assert "EXCLUDED" not in str(result)


@pytest.mark.parametrize("problem", ["revoked", "changed", "conflict", "expired"])
def test_change_during_selection_stops_trial(example, problem):
    state, answer, stages = example

    def mutate(*args):
        if problem == "revoked":
            state[2]["record_grants"].clear()
        elif problem == "changed":
            state[0]["releases"][0]["note"] += " correction"
        elif problem == "conflict":
            state[1] = replace(state[1], primary_status="CONFLICT")
        else:
            state[3] = SCHEDULED + timedelta(minutes=1)
        return answer(*args)

    with pytest.raises(Hold):
        run(state, mutate)
    assert stages == ["select"]


@pytest.mark.parametrize(
    "fields",
    [
        {"source": "https://boreal.invalid/news/2.1"},
        {"source": "https://BOREAL.invalid:443/news/2.1?utm_source=example"},
        {"lab": "ＫＡＩＲＯ   Lab", "model": "Ｋairo   Search ３"},
        {"lab": "Kairo Lab", "model": "Kairo Search 3"},
    ],
)
def test_conflicting_row_is_never_forwarded(example, fields):
    state, answer, stages = example
    state[0]["releases"][1].update(fields)
    with pytest.raises(Hold, match="EVIDENCE_REQUIRED"):
        run(state, answer)
    assert not stages
