"""No remote calls. Only a confirmed, settled cap may enable the next test."""

from dataclasses import asdict

import pytest

from pjt03.common.config import Hold
from pjt03.editorial.selection import ROOT
from pjt03.run_control.costs import HELIUM, Usage


@pytest.fixture(autouse=True)
def probe_path(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))


def receipt(cap):
    return dict(
        event_id="fiction",
        request_hash=str(cap),
        stage="article",
        simulated=False,
        route=asdict(HELIUM),
        status="SETTLED",
        outcome="DONE",
        output_hash="",
        max_output=cap,
        reserved_micro_usd=HELIUM.micros(8192, cap),
        actual_micro_usd=HELIUM.micros(900, cap),
        usage=asdict(Usage(900, 0, cap, 0, 0)),
    ), str(cap)


def trial(send, read=receipt, ceiling=40960):
    from record_limit_probe import probe_article

    return probe_article(send, read, event_id="fiction", ceiling=ceiling)


@pytest.mark.parametrize("completed_at", [16384, 24576, 32768, 40960, None])
def test_halt_at_first_draft_or_fifth_multiple(completed_at):
    from record_limit_probe import OUTPUT_STEPS

    calls = []

    def send(cap):
        calls.append(cap)
        if cap == completed_at:
            return {"title": "架空の短報"}
        raise Hold("ARTICLE_OUTPUT_LIMIT")

    if completed_at:
        assert trial(send)["title"] == "架空の短報"
    else:
        with pytest.raises(Hold, match="ARTICLE_OUTPUT_LIMIT"):
            trial(send)
    assert calls == list(range(16384, (completed_at or 40960) + 1, 8192))
    assert sum(receipt(cap)[0]["reserved_micro_usd"] for cap in OUTPUT_STEPS) == 909312


@pytest.mark.parametrize(
    "delta",
    [
        {"status": "RESERVED"},
        {"simulated": True},
        {"outcome": "UNKNOWN"},
        {"reason": "COST_OVERRUN"},
        {"event_id": "other"},
        {"request_hash": "other"},
        {"max_output": 24576},
        {"stage": "check"},
        {"output_hash": "nonempty"},
        {"usage": None},
        {"route": {}},
        {"reserved_micro_usd": 1},
        {"actual_micro_usd": 1},
        *[{"usage": asdict(Usage(900, 0, n, 0, 0))} for n in [-1, 16383, 16385, None]],
        {"usage": asdict(Usage(900, 1, 16383, 0, 0))},
    ],
)
def test_block_unverified_increase(delta):
    calls = []

    def send(cap):
        calls.append(cap)
        raise Hold("ARTICLE_OUTPUT_LIMIT")

    def changed(cap):
        row, key = receipt(cap)
        return row | delta, key

    with pytest.raises(Hold, match="UNVERIFIED_LIMIT"):
        trial(send, changed)
    assert calls == [16384]


@pytest.mark.parametrize(
    "reason", ["INVALID_OUTPUT", "BUDGET_BLOCKED", "OUTCOME_UNKNOWN", "PERMISSION_CHANGED"]
)
def test_no_retry_on_other_errors(reason):
    def send(cap):
        raise Hold(reason)

    with pytest.raises(Hold, match=reason):
        trial(send, lambda _: pytest.fail("unexpected escalation"))


def test_permission_ceiling():
    calls = []

    def send(cap):
        calls.append(cap)
        raise Hold("ARTICLE_OUTPUT_LIMIT")

    for value in [0, 8192, 40961, 65536, True, 16384.0]:
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            trial(send, ceiling=value)
    assert not calls
    with pytest.raises(Hold, match="ARTICLE_OUTPUT_LIMIT"):
        trial(send, ceiling=24576)
    assert calls == [16384, 24576]
