"""Synthetic record briefs. No external requests or production grants."""

from dataclasses import asdict, replace
from datetime import date, datetime, timedelta

import pytest

from pjt03.common.clock import JST, millis
from pjt03.common.config import Hold
from pjt03.discovery.briefs import (
    CURVE,
    FIELDS,
    LICENSE,
    OPERATIONS,
    RecordDecision,
    check_publication,
    grant_id,
    prepare_brief,
    release_window,
)
from pjt03.discovery.parsers import durability
from pjt03.discovery.runs import Policy

OBSERVED = datetime(2026, 12, 19, 16, tzinfo=JST)
SCHEDULED = datetime(2026, 12, 20, 7, tzinfo=JST)
CHANGE = "Added a document import option"


def _case(**scope):
    until = millis(SCHEDULED + timedelta(days=3))
    policy = Policy("durability", "fixture", until, 60)
    binding = dict(
        grant="fixture-owner",
        purpose="early",
        until=until,
        discovery_plan=dict(
            metadata=True,
            routes=["durability"],
            policy_id="fixture",
            until=until,
            min_interval_s=60,
        ),
        discovery={"durability": policy.fingerprint},
    )
    rule = dict(
        fields=list(FIELDS),
        operations=list(OPERATIONS),
        dataset=CURVE,
        provider_url="https://dataset.invalid/chart/",
        license="CC BY 4.0 International",
        terms_and_robots_checked=True,
        release_day_verified=True,
        basis="https://dataset.invalid/terms",
        issued_at=millis(OBSERVED) - 1,
        until=until,
    )
    rule.update(scope)
    key = grant_id(binding, rule)
    binding["record_grants"] = {key: rule}
    decision = RecordDecision(
        record_id="fixture-a",
        issuer="Boreal",
        model="Aurora 2.1",
        release="2.1",
        action="update",
        change_span=(0, len(CHANGE)),
        specific_change_verified=True,
        grant_id=key,
        primary_status="UNREGISTERED",
        unambiguous=True,
        permitted_material=True,
        excluded=False,
    )
    row = dict(
        id="fixture-a",
        lab="Boreal",
        model="Aurora 2.1",
        date="2026-12",
        day="2026-12-18",
        sourcing="primary",
        source="https://boreal.invalid/news/2.1",
        note=CHANGE,
        frontier=False,
        tags=[],
    )
    data = dict(
        title="Fixture",
        url="https://dataset.invalid/chart/",
        license="CC BY 4.0 International",
        cite_as="Fixture charts",
        data_through="2026-12-19",
        releases=[
            row,
            dict(row, id="fixture-b", lab="Cloud", model="Sky 5", source="https://sky.invalid/v5"),
        ],
    )
    return data, decision, binding


def _prepare(data, decision, binding, when=SCHEDULED):
    return prepare_brief(
        data, decision, binding, observed_at=OBSERVED, now=OBSERVED, scheduled_at=when
    )


def test_grant_covers_two_issuers_without_new_fetch_or_note_in_discovery():
    data, decision, binding = _case()
    first = _prepare(data, decision, binding)
    other = replace(decision, record_id="fixture-b", issuer="Cloud", model="Sky 5", release="5")
    second = _prepare(data, other, binding)
    assert first.event_id != second.event_id
    for brief in (first, second):
        assert brief.note == CHANGE and brief.evidence_kind == "release_record"
        assert all(
            value in brief.credit
            for value in (
                CURVE,
                LICENSE,
                brief.decision.record_id,
                "Fixture charts",
                "2026-12-19",
                "日本語で要約・編集",
            )
        )
        assert CHANGE not in repr(brief)
        with pytest.raises(Hold, match="EVIDENCE_CHANGED"):
            check_publication(brief, brief.decision, binding, approved_version=None, now=SCHEDULED)
        check_publication(
            brief, brief.decision, binding, approved_version=brief.version, now=SCHEDULED
        )
    assert all("note" not in asdict(hit) for hit in durability(data)[1])


@pytest.mark.parametrize(
    "scope",
    [
        {"operations": ["fetch"]},
        {"operations": [k for k in OPERATIONS if k != "gemini"]},
        {"fields": [k for k in FIELDS if k != "note"]},
        {"terms_and_robots_checked": False},
        {"release_day_verified": False},
        {"issued_at": millis(OBSERVED) + 1},
        {"until": millis(SCHEDULED)},
        {"revoked": True},
    ],
)
def test_incomplete_grant_rejected_before_reading_record(scope):
    _, decision, binding = _case(**scope)
    with pytest.raises(Hold, match="PERMISSION_DENIED"):
        _prepare(None, decision, binding)


def test_no_default_record_grant():
    _, decision, binding = _case()
    del binding["record_grants"]
    with pytest.raises(Hold, match="PERMISSION_DENIED"):
        _prepare(None, decision, binding)


@pytest.mark.parametrize(
    "change",
    [
        {"primary_status": status}
        for status in ("REGISTERED", "REVOKED", "FAILED", "CONFLICT", "REJECTED")
    ]
    + [
        {"unambiguous": False},
        {"excluded": True},
        {"specific_change_verified": False},
        {"permitted_material": False},
        {"issuer": "Other"},
        {"release": "2"},
        {"action": "other"},
        {"change_span": (-1, 2)},
        {"change_span": (0, 1000)},
    ],
)
def test_no_fallback_for_primary_conflict_or_incomplete_match(change):
    data, decision, binding = _case()
    with pytest.raises(Hold, match="EVIDENCE_REQUIRED"):
        _prepare(data, replace(decision, **change), binding)


@pytest.mark.parametrize(
    "change",
    [
        {"source": "http://localhost/"},
        {"source": None},
        {"sourcing": "secondary"},
        {"day": None},
        {"day": "2026-12-20"},
        {"note": ""},
        {"note": "Aurora 2.1"},
    ],
)
def test_record_exclusions(change):
    data, decision, binding = _case()
    data["releases"][0].update(change)
    with pytest.raises(Hold):
        _prepare(data, decision, binding)


def test_duplicate_id_held():
    data, decision, binding = _case()
    data["releases"][1]["id"] = decision.record_id
    with pytest.raises(Hold, match="EVIDENCE_REQUIRED"):
        _prepare(data, decision, binding)


def test_release_day_window_and_live_cutoff():
    day = date(2026, 12, 18)
    start, end = release_window(day)
    last = start + timedelta(hours=72)
    assert end == datetime(2026, 12, 19, 21, tzinfo=JST)
    assert last == datetime(2026, 12, 20, 19, tzinfo=JST)
    case = _case()
    for at in (
        end - timedelta(seconds=1),
        last + timedelta(seconds=1),
        SCHEDULED + timedelta(days=1),
    ):
        with pytest.raises(Hold, match="OUTSIDE_WINDOW"):
            _prepare(*case, when=at)
    for at in (end, last):
        brief = _prepare(*case, when=at)
        check_publication(brief, case[1], case[2], approved_version=brief.version, now=at)
    with pytest.raises(Hold, match="OUTSIDE_WINDOW"):
        check_publication(
            brief, case[1], case[2], approved_version=brief.version, now=last + timedelta(seconds=1)
        )


def test_region_and_invalid_zone():
    start, end = release_window(date(2026, 3, 8), "America/New_York")
    assert end - start == timedelta(hours=23)
    with pytest.raises(Hold, match="INVALID_RELEASE_DAY"):
        _prepare(*_case(zone="invalid/zone"))


@pytest.mark.parametrize(
    "reason", ["correction", "credit", "revocation", "regrant", "blocked", "expiry"]
)
def test_recheck_approved_version(reason):
    data, decision, binding = _case(until=millis(SCHEDULED) + 1000)
    approved = _prepare(data, decision, binding)
    now = SCHEDULED
    if reason == "correction":
        data["releases"][0]["note"] += " (revised)"
    if reason == "credit":
        data["cite_as"] = "Revised attribution"
    current = _prepare(data, decision, binding)
    if reason == "revocation":
        binding["record_grants"].clear()
    if reason == "regrant":
        _, _, binding = _case(issued_at=millis(OBSERVED))
    if reason == "blocked":
        decision = replace(decision, excluded=True)
    if reason == "expiry":
        now += timedelta(seconds=1)
    with pytest.raises(Hold):
        check_publication(current, decision, binding, approved_version=approved.version, now=now)


def test_two_active_scopes_must_be_reconciled():
    data, decision, binding = _case()
    _, _, another = _case(issued_at=millis(OBSERVED))
    binding["record_grants"].update(another["record_grants"])
    with pytest.raises(Hold, match="PERMISSION_DENIED"):
        _prepare(data, decision, binding)


@pytest.mark.parametrize(
    "change", [{"purpose": "candidate"}, {"paused": True}, {"revoked": True}, {"grant": "reissued"}]
)
def test_reject_changed_operating_scope(change):
    data, decision, binding = _case()
    binding.update(change)
    with pytest.raises(Hold, match="PERMISSION_DENIED"):
        _prepare(data, decision, binding)


@pytest.mark.parametrize(
    "start,end,expected",
    [(1, 1, "before_grant"), (0, 0, "expired"), (-1, -1, "expired"), (0, 1, None), (-1, 1, None)],
)
def test_record_grant_boundaries_preserve_verdict_and_observation(start, end, expected):
    from pjt03.discovery.briefs import RecordHold

    data, decision, binding = _case(
        issued_at=millis(OBSERVED) + start, until=millis(SCHEDULED) + end
    )
    if expected:
        with pytest.raises(RecordHold, match="PERMISSION_DENIED") as error:
            _prepare(data, decision, binding)
        assert error.value.category == expected
    else:
        assert _prepare(data, decision, binding).observed_at == millis(OBSERVED)
