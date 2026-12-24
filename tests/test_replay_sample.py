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
