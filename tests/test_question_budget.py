"""Owner-only quiz budget boundary and a successful draft without an answer."""

import pytest
from test_early_harvest import ir
from test_early_operations import isolated as isolated
from test_operations import env as env
from test_operations import mock_services, wake

from pjt03.adapters import models
from pjt03.common.config import OperationsLedger
from pjt03.daily.calls import daily_limits
from pjt03.editorial.paper_pilot import LIMITS
from pjt03.run_control.costs import ROUTES, Usage


@pytest.mark.parametrize("day, cap", [(18, 2560), (21, 8192)])
def test_quiz_output_exhausted(isolated, monkeypatch, day, cap):
    store, clock = isolated
    clock.at = clock.at.replace(day=day)
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    original = models.decode_reply

    def decode(route, reply):
        if calls[-1] == "question":
            assert route.effort == "high"
            return None, Usage(100, 0, cap, 0, 0)
        return original(route, reply)

    monkeypatch.setattr(models, "decode_reply", decode)
    assert wake(isolated) == "DONE"
    (row,) = store.query("NEWS", "")
    assert row["state"] == "READY" and row["item"]["question"] is None
    assert row["question_issue"] == "QUESTION_OUTPUT_LIMIT"
    (q,) = [r for r in store.query("PROBE#" + row["due"], "TRY#") if r["stage"] == "question"]
    assert q["max_output"] == cap and q["status"] == "SETTLED"
    assert q["reserved_micro_usd"] == ROUTES["question"].micros(10240, cap)
    assert (
        daily_limits(OperationsLedger("daily"), clock.at.date())["question"] == LIMITS["question"]
    )
