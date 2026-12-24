from datetime import date
from types import SimpleNamespace

from test_replay_bulletins import FIRST, bundle, feed, replay

from scripts import replay_sample as sample


def test_pick_uses_only_same_issue_and_skips_missing_permissions_and_duplicates():
    start = FIRST.replace(day=24)
    _, extras = replay(cloud=feed(), data=bundle(), first=start, last=start)
    first, second, *_ = extras[start.isoformat()]
    sample_rows = {"2026-12-24": [first, second], "2026-12-23": [first], "2026-12-22": []}
    picked = sample.choose(sample_rows, lambda n, r: True)
    assert [x["issue"] for x in picked] == ["2026-12-23", "2026-12-24"]
    assert [x["name"] for x in picked] == [first[0], second[0]]
    assert sample.choose(sample_rows, lambda n, r: n == second[0]) == [picked[-1]]


def test_no_draft_leaks_on_rejection_or_failed_verification(monkeypatch):
    event = SimpleNamespace(routes=("bulletin",))
    monkeypatch.setattr(sample, "inputs", lambda *a, **kw: ("prompt", b"wire"))
    monkeypatch.setattr(sample, "checked_selection", lambda ev, out: SimpleNamespace(included=out))

    def generate(sel, row, *a, **kw):
        row.update(status="HELD", reason="EVIDENCE_REQUIRED", held_article="never", proof="never")

    monkeypatch.setattr(sample, "generate_selected", generate)
    for included, reason in [(False, "EXCLUDED"), (True, "EVIDENCE_REQUIRED")]:
        assert sample.evaluate(
            event, "trial", (), lambda *a, result=included: result, date(2026, 12, 25)
        ) == (
            reason,
            None,
        )


def test_expansion_keeps_issue_and_never_repeats_prior_attempts():
    import pytest

    start = FIRST.replace(day=24)
    _, extras = replay(cloud=feed(), data=bundle(), first=start, last=start)
    first, second, *_ = extras[start.isoformat()]
    rows = {"2026-12-24": [first, second, second], "2026-12-23": [first]}
    prior = {sample.bulletins.identity(first[1]): "2026-12-23"}
    assert len(sample.remaining(rows, lambda *_: True, {})) == 2
    assert sample.remaining(rows, lambda *_: True, prior) == [
        dict(issue="2026-12-24", name=second[0], row=second[1])
    ]
    with pytest.raises(ValueError):
        sample.remaining({"2026-12-24": [first]}, lambda *_: True, prior)


def test_expansion_prioritizes_at_issue_and_reuses_decision(monkeypatch):
    event = SimpleNamespace(routes=("bulletin",))
    edition, release = date(2026, 12, 25), object()
    calls = []
    selected = SimpleNamespace(included=True)
    decision = {"decision": "included"}

    def inputs(ev, stage, **kwargs):
        assert kwargs["early"] and kwargs["daily"] and kwargs["edition"] == edition
        return "prompt", b"wire"

    def check(ev, output):
        assert ev is event and output is decision
        return selected

    def priority(sel, at):
        assert sel is selected and at is release
        return (1,)

    def generate(sel, row, grant, invoke, banned, **kwargs):
        assert sel is selected and kwargs["auto_repair"] and kwargs["allow_brief"]
        assert kwargs["product_review"] and not kwargs["with_question"]
        invoke(event, "check")
        row.update(status="HELD", reason="EVIDENCE_REQUIRED", held_article="not for display")

    def send(stage, phase, *args):
        calls.append((stage, phase))
        return decision

    monkeypatch.setattr(sample, "inputs", inputs)
    monkeypatch.setattr(sample, "checked_selection", check)
    monkeypatch.setattr(sample, "priority", priority)
    monkeypatch.setattr(sample, "generate_selected", generate)
    order, output = sample.selection_trial(event, send, edition, release)
    assert order == (1,)
    assert sample.draft_trial(event, output, "trial", (), send, edition, release) == (
        "EVIDENCE_REQUIRED",
        None,
    )
    assert calls == [("select", "initial"), ("check", "initial")]
