"""Public publication metrics and integrity checks on real published editions."""

from datetime import timedelta

from test_daily_desk import CUTOFF, MORNING, night, queue
from test_daily_desk import desk as desk

from pjt03.daily.publication import prepare_issue, publication_metrics


def _expected(
    approved_at_cutoff: int | None,
    publishable_at_release: int | None,
    publication_limit: int | None,
    publication_integrity: str | None,
) -> dict[str, int | str | None]:
    return dict(
        approved_at_cutoff=approved_at_cutoff,
        publishable_at_release=publishable_at_release,
        publication_limit=publication_limit,
        publication_integrity=publication_integrity,
    )


def test_cutoff_boundary_expiring_and_late_approval_metrics(desk):
    night(desk)
    for key in ("before", "exact", "late"):
        queue(desk, key)
    queue(desk, "expiring", deadline=MORNING)
    desk.decide(
        "before", 1, "approve", "before cutoff", confirmed=True, confirmed_article_format="legacy"
    )
    desk.decide(
        "expiring",
        1,
        "approve",
        "expires at release",
        confirmed=True,
        confirmed_article_format="legacy",
    )
    desk.clock.at = CUTOFF
    desk.decide(
        "exact", 1, "approve_both", "at cutoff", confirmed=True, confirmed_article_format="legacy"
    )
    desk.clock.advance(1)
    desk.decide(
        "late", 1, "approve", "after cutoff", confirmed=True, confirmed_article_format="legacy"
    )
    desk.clock.at = MORNING
    issue = desk.publish()
    assert issue["ids"] == ["before", "exact"]
    assert issue["pending"] == 1 and issue["stale"] == 1
    assert publication_metrics(issue) == _expected(3, 2, 3, "OK")


def test_cutoff_expiry_then_hide_and_retry_preserve_snapshot(desk):
    night(desk)
    for ms in (-1, 0, 1):
        key = f"deadline-{ms}"
        queue(desk, key, deadline=CUTOFF + timedelta(milliseconds=ms))
        desk.decide(key, 1, "approve", "承認", confirmed=True, confirmed_article_format="legacy")
    queue(desk, "damaged", deadline=MORNING)
    desk.decide("damaged", 1, "approve", "承認", confirmed=True, confirmed_article_format="legacy")
    for key in ("deadline-0", "damaged"):
        old = desk.store.get("NEWS", key)
        old.pop("evidence")
        desk.store.commit(old)
    queue(desk, "published")
    desk.decide(
        "published", 1, "approve", "承認", confirmed=True, confirmed_article_format="legacy"
    )
    desk.clock.at = MORNING
    issue = desk.publish()
    assert publication_metrics(issue) == _expected(2, 1, 3, "OK")
    desk.decide("published", desk.detail("published")["version"], "hide", "掲載後の取り下げ")
    assert not desk.listing()[0]
    for minute in (5, 10):
        desk.clock.at = MORNING + timedelta(minutes=minute)
        assert desk.publish() == issue
        assert publication_metrics(desk.publish()) == _expected(2, 1, 3, "OK")


def test_exact_zero_metrics_and_legacy_missing_snapshot(desk):
    night(desk)
    desk.clock.at = MORNING
    issue = desk.publish()
    assert issue["ids"] == []
    assert publication_metrics(issue) == _expected(0, 0, 3, "OK")
    legacy = {k: v for k, v in issue.items() if k != "publication_snapshot"}
    assert publication_metrics(legacy) == _expected(None, None, None, None)


def test_overflow_limit_and_integrity_states_from_issue_copies(desk):
    night(desk)
    for key, age in (("first", 12), ("second", 14), ("third", 16), ("fourth", 18)):
        queue(desk, key, age=age)
        desk.decide(key, 1, "approve", "ok", confirmed=True, confirmed_article_format="legacy")
    desk.clock.at = MORNING
    issue = desk.publish()
    ids, seals = issue["ids"], issue["seals"]
    assert len(ids) == 3 and issue["carry"] == 1
    assert publication_metrics(issue) == _expected(4, 4, 3, "OK")
    cases = [
        (issue | {"publication_snapshot": None}, _expected(None, None, None, "UNKNOWN")),
        (issue | {"ids": ["bad-id", *ids[1:]]}, _expected(4, 4, 3, "UNAPPROVED")),
        (issue | {"seals": ["bad-seal", *seals[1:]]}, _expected(4, 4, 3, "UNAPPROVED")),
        (issue | {"ids": ids[:2], "seals": seals[:2]}, _expected(4, 4, 3, "PARTIAL")),
        (issue | {"ids": [], "seals": []}, _expected(4, 4, 3, "MISSING")),
        (
            issue | {"ids": list(reversed(ids)), "seals": list(reversed(seals))},
            _expected(4, 4, 3, "MISMATCH"),
        ),
    ]
    for mutated, expected in cases:
        assert publication_metrics(mutated) == expected


def test_uncapped_selection_keeps_approval_expiry_ranking_and_integrity(desk):
    night(desk)
    for n in range(20):
        key = f"entry-{n:02d}"
        queue(desk, key, age=12 + n, deadline=MORNING if n == 18 else None)
        if n != 19:
            desk.decide(key, 1, "approve", "ok", confirmed=True, confirmed_article_format="legacy")
    issue, changes = prepare_issue(desk.rows(), {}, MORNING, desk.permit.grant, limit=None)
    assert issue["ids"] == [f"entry-{n:02d}" for n in range(18)]
    assert len(changes) == 18 and issue["carry"] == 0
    assert issue["pending"] == issue["stale"] == 1
    assert publication_metrics(issue) == _expected(19, 18, None, "OK")
    partial = dict(issue, ids=issue["ids"][:5], seals=issue["seals"][:5])
    assert publication_metrics(partial) == _expected(19, 18, None, "PARTIAL")
    snapshot = issue["publication_snapshot"]
    snapshot.pop("publication_limit")
    assert publication_metrics(issue)["publication_integrity"] == "UNKNOWN"
