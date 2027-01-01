"""Only the owner desk can suggest leaving a new draft undecided."""

from datetime import date, timedelta

import pytest
from test_early_harvest import ir
from test_early_operations import _eight_papers
from test_early_operations import isolated as isolated
from test_operations import call, mock_services, wake
from test_operations import env as env

from pjt03.common.clock import millis
from pjt03.common.config import Hold, Source, digest, encoded
from pjt03.daily import early, followup, retention
from pjt03.daily.approval import article_seal
from pjt03.daily.desk import Desk, minute
from pjt03.editorial.checks import article_fields
from pjt03.editorial.events import Announcement, Event, Story
from pjt03.operations import discovery, runtime


@pytest.fixture
def mixed(isolated, monkeypatch):
    store, clock = isolated
    day = date(2026, 12, 23)
    clock.at = early.START.replace(day=22, hour=16)
    mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert wake(isolated) == "DONE"
    (normal,) = store.query("NEWS", "")
    binding = store.get("SETUP", "READY")
    discovery.configure(
        binding,
        dict(
            routes=["web_search"],
            metadata=True,
            search_bounds_verified=True,
            policy_id="early-example",
            min_interval_s=300,
            until=millis(early.STOP),
        ),
    )
    plan = binding["discovery_plan"]
    binding.setdefault("primary_approvals", [])
    binding.setdefault("release_grants", {})
    permit = runtime.active(store, clock.at)
    desk = Desk(store, clock, permit)
    ev = normal["evidence"]
    article = {k: v for k, v in normal["item"].items() if k in article_fields(normal["item"])}
    selection = dict(normal["selection"], deadline=None)
    proof = dict(claims=ev["claims"], reference=ev["reference"])
    published_at = millis(minute(date(2026, 12, 22), 12))
    ids = []
    for i in range(5):
        eid = digest(encoded(["fact-replay-fixture", i]))
        url = f"https://lab.example.org/releases/replay-{i}"
        approval = digest(encoded(["approval", eid]))
        rights = dict(
            approval=approval,
            source_kind="official",
            source_date="2026-12-22",
            event=eid,
            plan=digest(encoded(plan)),
            grant=permit.grant,
            day=day.isoformat(),
            basis=f"https://lab.example.org/terms/replay-{i}",
            review_until=millis(minute(day, 7, 15)) // 1000,
            until=min(plan["until"], permit.until),
            routes=["web_search"],
            replay_id=f"replay-{i}",
        )
        binding["primary_approvals"].append(approval)
        binding["release_grants"][approval] = digest(encoded(rights))
        store.commit(binding)
        source = Source(
            "official",
            url,
            enabled=True,
            allow_fetch=True,
            allow_metadata=True,
            allow_description_hash=True,
            allow_model_input=True,
            expires_at=permit.until,
            reviewed_on="2026-12-22",
            min_interval_s=300,
            policy_id="official-v1",
        )
        story = Story(
            url,
            ev["original_title"],
            published_at,
            ev["source_version"],
            tuple(ev["facts"]),
            Announcement("Lab", f"Replay {i}", date(2026, 12, 22), "1.0", "release", url),
            source,
            digest(encoded(ev["facts"])),
        )
        event = Event(eid, (story,))
        record = dict(
            status="DRAFT",
            event_id=eid,
            article=article,
            selection=selection,
            proof=proof,
            question=normal["item"].get("question"),
        )
        assert desk.enqueue(day, event, record, release=dict(rights=rights, version=story.version))
        ids.append(eid)
    return desk, normal["sk"], ids


def suggestions(isolated):
    items = call(isolated, "admin/desk")["articles"]
    return [item for item in items if "reserve_suggestion" in item]


def approve(isolated, row):
    call(
        isolated,
        "admin/decision",
        dict(
            id=row["sk"],
            version=row["revision"],
            action="approve",
            confirmed=True,
            confirmed_article_format="legacy",
            reason="確認",
        ),
    )


@pytest.fixture
def shortlist(isolated, monkeypatch):
    store, clock = isolated
    clock.at = minute(early.WEEK_FIRST - timedelta(days=1), 16)
    calls = _eight_papers(isolated, monkeypatch)
    assert wake(isolated) == "DONE"
    rows = list(store.query("NEWS", ""))
    assert len(rows) == 5
    assert not suggestions(isolated)
    approve(isolated, rows[0])
    return calls


def test_owner_hint_is_single_read_only_and_only_before_first_cutoff(isolated, shortlist):
    store, clock = isolated
    before = list(store.query("NEWS", ""))
    calls = shortlist.copy()
    (hint,) = suggestions(isolated)
    assert hint["reserve_suggestion"] is True
    assert hint["state"] == "READY" and not hint["carried"]
    assert hint["approval_day"] == str(early.WEEK_FIRST)
    assert suggestions(isolated) == [hint]
    assert list(store.query("NEWS", "")) == before
    assert not store.get("ISSUE", hint["approval_day"])
    clock.at = minute(early.WEEK_FIRST, 6, 45)
    assert suggestions(isolated)[0]["id"] == hint["id"]
    clock.advance(1)
    assert not suggestions(isolated)
    assert shortlist == calls


def test_invalid_approved_draft_does_not_cover_the_morning(isolated, shortlist):
    store, _ = isolated
    approved = next(row for row in store.query("NEWS", "") if row["state"] == "APPROVED")
    approved["seal"] = "invalid"
    store.commit(approved)
    assert not suggestions(isolated)
    approved = store.get("NEWS", approved["sk"])
    approved["deadline"] = millis(minute(early.WEEK_FIRST, 7))
    approved["seal"] = article_seal(approved)
    store.commit(approved)
    assert not suggestions(isolated)


def test_no_suggestion_for_ineligible_or_unverified_material(isolated, shortlist):
    store, _ = isolated
    expired, stale, altered, urgent = [
        row for row in store.query("NEWS", "") if row["state"] == "READY"
    ]
    expired["expired"] = True
    stale["published_at"] = stale["carry_until"] * 1000 - 168 * 3600_000 - 1
    altered["proof_binding"] = "invalid"
    urgent["deadline"] = urgent["carry_until"] * 1000
    store.commit(expired, stale, altered, urgent)
    assert not suggestions(isolated)


def test_live_permission_must_outlast_tomorrows_purge(isolated, shortlist):
    store, _ = isolated
    assert len(suggestions(isolated)) == 1
    binding = store.get("SETUP", "READY")
    binding["until"] = millis(minute(early.WEEK_FIRST + timedelta(days=1), 7, 15))
    store.commit(binding)
    items = call(isolated, "admin/desk")["articles"]
    assert len(items) == 5
    assert all("reserve_suggestion" not in item for item in items)


def test_shared_slots_can_cover_today_but_never_suggest_a_one_day_replay(isolated, mixed):
    desk, normal, replays = mixed
    store, _ = isolated
    approve(isolated, store.get("NEWS", replays[0]))
    (hint,) = suggestions(isolated)
    assert hint["id"] == normal and hint["slots"]["approved"] == 1
    approve(isolated, store.get("NEWS", normal))
    assert not suggestions(isolated)
    assert not desk.listing()[0]


def test_uncapped_mixed_edition_has_no_slot_banner_or_reserve_hint(isolated, mixed, monkeypatch):
    desk, normal, replays = mixed
    store, clock = isolated
    approve(isolated, store.get("NEWS", normal))
    assert any("slots" in row for row in desk.admin())
    # Run the manual publication policy against the same approved source grants.
    monkeypatch.setattr(desk.store, "publish_all_approved", True, raising=False)
    assert all("slots" not in row and "reserve_suggestion" not in row for row in desk.admin())
    for key in replays:
        approve(isolated, store.get("NEWS", key))
    clock.at = minute(clock.at.date() + timedelta(days=1), 7)
    issue = desk.publish()
    assert set(issue["ids"]) == {normal, *replays}
    assert not issue.get("replay_overflow") and not issue["carry"]


def test_saved_fact_replay_shared_limit_no_rollover_and_no_refill(isolated, mixed):
    desk, normal, ids = mixed
    store, clock = isolated
    day = date(2026, 12, 23)
    dashboard = call(isolated, "admin/desk")
    articles = dashboard["articles"]
    assert len(articles) == 6
    assert {a["id"] for a in articles if a.get("fact_replay")} == set(ids)
    assert all(a["freshness_hours"] == 72 for a in articles if a.get("fact_replay"))
    assert all(a["slots"] == dict(day=str(day), limit=5, approved=0) for a in articles)
    assert all(
        not a["returnable"] and a["approval_last"] == str(day)
        for a in articles
        if a.get("fact_replay")
    )
    for article in articles:
        desk.decide(
            article["id"],
            article["version"],
            "approve",
            "",
            confirmed=True,
            confirmed_article_format="legacy",
        )
    ranked = sorted(desk.admin(), key=lambda a: a["slots"]["rank"])
    assert ranked[0]["id"] == normal
    overflow = ranked[-1]["id"]
    assert overflow in ids
    clock.at = minute(day, 7)
    issue = desk.publish()
    assert issue["ids"] == [a["id"] for a in ranked[:5]]
    assert issue["carry"] == 0 and issue["replay_overflow"] == 1
    closed = next(a for a in desk.admin() if a["id"] == overflow)
    assert closed["publication_closed"] and "freshness_hours" not in closed
    assert "fact_replay" not in desk.detail(ranked[1]["id"])
    today = call(isolated, "admin/desk")["insights"]["days"][-1]
    assert today["fact_replay"] == dict(drafts=5, approved=5, published=4)
    clock.at = minute(day, 7, 15)
    retention.expire(store, clock.at)
    clock.at += timedelta(days=1)
    assert not desk.publish()["ids"]


def test_saved_fact_replay_rejection_does_not_refill(isolated, mixed, monkeypatch):
    _, normal, ids = mixed
    desk, _, _ = mixed
    store, clock = isolated
    day = date(2026, 12, 23)
    version = store.get("NEWS", ids[0])["revision"]
    with pytest.raises(Hold, match="INVALID_ACTION"):
        desk.decide(ids[0], version, "rewrite", "見直し", confirmed=True)
    desk.decide(ids[0], version, "reject", "見送り")
    store.commit(
        dict(
            pk="CACHE",
            sk=f"SPARES#{day}",
            grant=desk.permit.grant,
            entries=[dict(sk="unused")],
            expires_at=int(clock.at.timestamp()) + 300,
        )
    )
    monkeypatch.setattr(followup, "_generate", lambda *a, **kw: pytest.fail("unexpected refill"))
    assert followup.follow_up(desk, day) is None
    assert normal not in ids
