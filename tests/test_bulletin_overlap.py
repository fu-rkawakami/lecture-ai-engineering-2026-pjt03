"""All announcements, decisions and transport responses are synthetic."""

import json
from datetime import timedelta
from unittest.mock import Mock

import pytest
from test_bulletin_updates import DAY, NOW, REGISTERED, YESTERDAY, atom, register, remove
from test_bulletin_updates import edition as edition
from test_discovery_pipeline import CURVE, DATA, RELEASE
from test_early_operations import isolated as isolated
from test_operations import call, mock_services, wake
from test_operations import env as env
from test_operations_cloud import job as job

from pjt03.adapters import models
from pjt03.common.config import encoded
from pjt03.daily.desk import minute
from pjt03.daily.harvest import HarvestError
from pjt03.discovery import bulletins as feeds
from pjt03.operations import bulletin_overlap as overlap
from pjt03.operations import bulletin_updates as updates
from pjt03.operations import discovery

LEAD = "Vertex AI Orchid Enterprise Document Search 2.1 is now generally available."
OTHER = "General availability of Vertex AI Orchid Enterprise Document Search 2.1."
GCP_FEED = feeds.FEEDS["gcp"][1]


def announcements(*texts):
    products = ("AI Platform", "AI Management", "AI Console")
    html = "".join(
        f"<h2>{product}</h2><h3>Feature</h3><p>{text}</p>"
        for product, text in zip(products, texts, strict=False)
    )
    return atom().split(b"<h2>AI Platform")[0] + html.encode() + b"]]></content></entry></feed>"


@pytest.mark.parametrize(
    "text",
    [
        OTHER.replace("2.1", "2.10"),
        OTHER.replace("Search", "Ranking"),
        LEAD.replace("generally available", "in public preview"),
    ],
)
def test_distinct_updates_keep_their_own_event(edition, text):
    desk, journal = edition
    register(desk, "gcp")
    journal.runs.get.return_value = announcements(LEAD, text)
    events, _, _ = updates.collect(desk, DAY, journal, [])
    assert len(events) == 2
    assert len({event.lead.url for event in events}) == 1


@pytest.mark.parametrize(
    "change",
    [" for Enterprise plans", " in region A", " with administrator access", ". Terms differ"],
)
def test_conditions_hold_the_whole_group_before_selection(edition, change):
    desk, journal = edition
    register(desk, "gcp")
    journal.runs.get.return_value = announcements(LEAD, OTHER, LEAD[:-1] + change + ".")
    for _ in range(2):
        metrics = {}
        assert updates.collect(desk, DAY, journal, [], metrics=metrics) == ([], {}, {"gcp": 3})
        assert metrics["bulletin_overlap_held"] == 3
    cache = desk.store.get("CACHE", f"OVERLAP#{DAY}")
    assert cache["expires_at"] == int(minute(DAY, 7, 15).timestamp())
    assert len(cache["rows"]) == 3
    assert {r["reason"] for r in cache["rows"]} == {"REVIEW_OVERLAP"}
    assert not desk.store.get("SETUP", "READY")["primary_approvals"]
    assert journal.runs.get.call_count == 1
    assert not desk.rows()


@pytest.mark.parametrize("offset", [0, 1, 7, 8])
@pytest.mark.parametrize("state", ["READY", "PUBLISHED"])
def test_recent_edition_boundary_preserves_sealed_history(edition, offset, state):
    desk, journal = edition
    register(desk, "gcp")
    journal.runs.get.return_value = announcements(OTHER)
    day = str(DAY - timedelta(days=offset))
    pair = overlap.signature(str(YESTERDAY), ["AI Console", "Feature " + LEAD])
    previous = dict(
        pk="NEWS",
        sk="prior",
        state=state,
        grant=desk.permit.grant,
        due=day,
        release=dict(rights=dict(bulletin="gcp", availability=list(pair))),
    )
    issue = dict(pk="ISSUE", sk=day, ids=["prior"])
    desk.store.commit(previous, issue)
    events, _, _ = updates.collect(desk, DAY, journal, [])
    assert len(events) == int(offset > 7)
    assert desk.store.get("NEWS", "prior") == previous
    assert desk.store.get("ISSUE", day) == issue


def test_one_source_does_not_imply_another_after_a_hold(edition):
    desk, journal = edition
    register(desk, "gcp")
    journal.runs.get.return_value = announcements(LEAD)
    key, _ = overlap.signature(str(YESTERDAY), ["AI Console", "Feature " + LEAD])
    desk.store.commit(
        dict(
            pk="BULLETINS",
            sk=str(YESTERDAY),
            state="DONE",
            grant=desk.permit.grant,
            overlap_groups=[key],
        )
    )
    events, _, _ = updates.collect(desk, DAY, journal, [])
    assert not events
    assert desk.store.get("BULLETINS", str(DAY))["overlap_count"] == 1


def test_two_authorized_sections_one_generation_and_approval(job, isolated, monkeypatch):
    desk, _ = job
    desk.clock.at = REGISTERED
    register(desk, "gcp")
    calls = mock_services(isolated, monkeypatch)
    monkeypatch.setattr("pjt03.daily.jobs.collect", Mock(side_effect=HarvestError("INVALID_FEED")))
    old = encoded(
        dict(DATA, data_through=str(YESTERDAY), releases=[dict(RELEASE, day="2026-11-01")])
    )
    from test_bulletin_updates import FACTS

    details = " " + " ".join(FACTS)
    feeds_by_url = {CURVE: old, GCP_FEED: announcements(LEAD + details, OTHER + details)}
    monkeypatch.setattr(discovery, "safe_get", lambda url, *a, **kw: feeds_by_url[url])
    send = models.send_once

    def respond(*args, **kwargs):
        reply = send(*args, **kwargs)
        result = json.loads(reply.body["text"])
        if calls[-1] == "select":
            result.update(evidence=1, condition=1)
        elif calls[-1] == "article":
            result = dict(basis=[dict(ref=1, quote=FACTS[0])], draft=result)
        elif calls[-1] == "check":
            for claim in result["claims"]:
                if claim["verdicts"][0]["kind"] == "fact":
                    claim["verdicts"][0]["evidence"] = ["S002"]
        reply.body["text"] = json.dumps(result, ensure_ascii=False)
        return reply

    monkeypatch.setattr(models, "send_once", respond)
    assert wake(isolated) == "WAITING"
    desk.clock.at = NOW
    assert wake(isolated) == "PARTIAL"
    (draft,) = call(isolated, "admin/desk")["articles"]
    assert calls == ["select", "article", "check", "question"]
    refs = draft["evidence_sources"]
    assert len(refs) == 2
    assert {r["display_name"] for r in refs} == {
        "Google Cloud（AI Platform）",
        "Google Cloud（AI Management）",
    }
    assert [r["fact_indices"] for r in refs] == [[0, 1], []]
    assert not call(isolated, "v1/news")["items"]
    call(
        isolated,
        "admin/decision",
        dict(
            id=draft["id"],
            version=draft["version"],
            action="approve_both",
            confirmed=True,
            confirmed_article_format="legacy",
            reason="架空資料を確認済み",
        ),
    )
    desk.clock.at = minute(DAY, 7)
    wake(isolated)
    (card,) = call(isolated, "v1/news")["items"]
    detail = call(isolated, "v1/news/" + card["entry_id"])
    assert [s["url"] for s in detail["sources"]] == [r["url"] for r in refs]
    assert [s["issuer"] for s in detail["sources"]] == [r["display_name"] for r in refs]
    assert {s["url"] for s in detail["sources"]} == {feeds.GCP + "#December_23_2026"}
    remove(desk, "gcp")
    assert not call(isolated, "v1/news")["items"]


@pytest.mark.parametrize(
    "first,second",
    [
        (
            "Customer Managed Encryption Keys is now generally available.",
            "General availability of Customer Managed Encryption Keys.",
        ),
        (
            LEAD.replace("generally available", "in preview"),
            LEAD.replace("generally available", "in public preview"),
        ),
    ],
)
def test_unversioned_or_ambiguous_stage_is_held(edition, first, second):
    desk, journal = edition
    register(desk, "gcp")
    journal.runs.get.return_value = announcements(first, second)
    metrics = {}
    assert updates.collect(desk, DAY, journal, [], metrics=metrics) == ([], {}, {"gcp": 2})
    assert metrics["bulletin_overlap_held"] == 2


@pytest.mark.parametrize("current", [True, False])
def test_specialized_feed_blocks_its_sibling_before_shortlist(edition, current):
    from types import SimpleNamespace

    from pjt03.operations.release_identity import note_id

    desk, journal = edition
    register(desk, "gcp")
    name = "Gemini Orchid Enterprise Search 2.1"
    date_key = str(YESTERDAY)
    existing = []
    if current:
        announcement = SimpleNamespace(day=YESTERDAY, product=name, release="GA")
        existing.append(
            SimpleNamespace(
                event_id="cloud-note",
                routes=("cloud_notes",),
                lead=SimpleNamespace(announcement=announcement),
            )
        )
    else:
        desk.store.commit(dict(pk="CLOUD_NOTES", sk=date_key, ids=[note_id(name, "GA", date_key)]))
    journal.runs.get.return_value = (
        announcements(LEAD, OTHER)
        .replace(b"Vertex AI Orchid Enterprise Document Search 2.1", name.encode())
        .replace(b"AI Platform", b"Gemini Enterprise Agent Platform")
    )
    assert updates.collect(desk, DAY, journal, existing) == ([], {}, {"gcp": 2})


def test_support_for_different_features_does_not_collide(edition):
    desk, journal = edition
    register(desk, "gcp")
    journal.runs.get.return_value = announcements(
        "Support for " + LEAD, "Support for " + LEAD.replace("Search", "Ranking")
    )
    assert len(updates.collect(desk, DAY, journal, [])[0]) == 2


@pytest.mark.parametrize("expired,expected", [(False, 0), (True, 1)])
def test_legacy_source_only_compared_inside_its_own_lifetime(edition, expired, expected):
    desk, journal = edition
    register(desk, "gcp")
    journal.runs.get.return_value = announcements(OTHER)
    previous = dict(
        pk="NEWS",
        sk="legacy",
        grant=desk.permit.grant,
        state="PUBLISHED",
        due=str(DAY - timedelta(days=8)),
        listed=str(DAY - timedelta(days=7)),
        release=dict(rights=dict(bulletin="gcp", source_date=str(YESTERDAY))),
        review_until=int(desk.now().timestamp()) + int(not expired),
        evidence=dict(facts=["AI Console", "Feature " + LEAD]),
    )
    desk.store.commit(previous)
    assert len(updates.collect(desk, DAY, journal, [])[0]) == expected
    assert desk.store.get("NEWS", "legacy") == previous


@pytest.mark.parametrize("stage,expected", [("GA", 0), ("Preview", 1)])
def test_only_management_section_remains_after_specialized_receipt(edition, stage, expected):
    from pjt03.operations.release_identity import note_id

    desk, journal = edition
    register(desk, "gcp")
    name = "Gemini Orchid Enterprise Search 2.1"
    desk.store.commit(
        dict(pk="CLOUD_NOTES", sk=str(YESTERDAY), ids=[note_id(name, stage, str(YESTERDAY))])
    )
    journal.runs.get.return_value = announcements(OTHER).replace(
        b"Vertex AI Orchid Enterprise Document Search 2.1", name.encode()
    )
    assert len(updates.collect(desk, DAY, journal, [])[0]) == expected


@pytest.mark.parametrize("prefix", ["Announcing ", "Announcing the ", "We are announcing the "])
def test_announcing_preserves_target_and_version(edition, prefix):
    desk, journal = edition
    register(desk, "gcp")
    journal.runs.get.return_value = announcements(
        LEAD, prefix + OTHER, prefix + OTHER.replace("Search", "Ranking")
    )
    metrics = {}
    events, _, _ = updates.collect(desk, DAY, journal, [], metrics=metrics)
    assert len(events) == 2 and metrics["bulletin_overlap_held"] == 0
    assert any("Ranking" in event.lead.facts[-1] for event in events)


@pytest.mark.parametrize("current", [True, False])
@pytest.mark.parametrize(
    "stage,text,held",
    [
        ("GA", "Announcing the " + OTHER, 0),
        ("GA", LEAD.replace(" is now", " model is now"), 1),
        ("GA", LEAD.replace(" is now", " and Gemini Orchid Ranking 2.1 are now"), 1),
        ("GA", "Gemini Orchid Ranking 2.1 and " + LEAD.replace(" is now", " are now"), 1),
        ("GA", LEAD[:-1] + " for Enterprise plans.", 1),
        ("GA", LEAD + " Available in one region.", 1),
        ("Available", LEAD, 1),
        ("GA", "Gemini Orchid Ranking 2.1 is now in public preview. " + LEAD, 1),
        (
            "Preview",
            "Gemini Orchid Ranking 2.1 is now generally available. "
            + LEAD.replace("generally available", "in preview"),
            1,
        ),
        (
            "GA",
            "Gemini Orchid Ranking 2.1 is now generally available. "
            + LEAD.replace(" is now", " is also"),
            1,
        ),
        (
            "GA",
            "Gemini Orchid Ranking 2.1 for Enterprise plans and "
            + LEAD.replace(" is now", " are now"),
            1,
        ),
        ("Preview", LEAD.replace("generally available", "in public preview"), 1),
    ],
)
def test_specialized_sections_keep_ambiguous_candidates(edition, current, stage, text, held):
    from types import SimpleNamespace

    from pjt03.operations.release_identity import note_id

    desk, journal = edition
    register(desk, "gcp")
    name = "Gemini Orchid Enterprise Search 2.1"
    existing = []
    if current:
        a = SimpleNamespace(day=YESTERDAY, product=name, release=stage)
        existing.append(
            SimpleNamespace(
                event_id="note", routes=("cloud_notes",), lead=SimpleNamespace(announcement=a)
            )
        )
    else:
        desk.store.commit(
            dict(pk="CLOUD_RECOVERY", sk=str(YESTERDAY), ids=[note_id(name, stage, str(YESTERDAY))])
        )
    journal.runs.get.return_value = announcements(
        text.replace("Vertex AI Orchid Enterprise Document Search 2.1", name)
    )
    metrics = {}
    assert updates.collect(desk, DAY, journal, existing, metrics=metrics) == ([], {}, {"gcp": 1})
    assert metrics["bulletin_overlap_held"] == held
    if held:
        (row,) = desk.store.get("CACHE", f"OVERLAP#{DAY}")["rows"]
        assert row["reason"] == "REVIEW_OVERLAP" and name in row["candidate"]["facts"][-1]


@pytest.mark.parametrize(
    "label",
    [
        "Version",
        "SDK",
        "Runtime",
        "Client Library",
        "Customer Managed Encryption Keys",
        "Google Cloud Client Library",
        "The AI Runtime",
        "New AI SDK",
        "Orchid AI Enterprise Document Search",
    ],
)
def test_version_alone_does_not_identify_the_product(edition, label):
    desk, journal = edition
    register(desk, "gcp")
    text = (
        label
        + " 2.1 is now generally available. This release improves reliability for AI workloads."
    )
    journal.runs.get.return_value = announcements(text, text)
    metrics = {}
    assert updates.collect(desk, DAY, journal, [], metrics=metrics) == ([], {}, {"gcp": 2})
    assert metrics["bulletin_overlap_held"] == 2


@pytest.mark.parametrize(
    "suffix",
    [
        " model",
        " and Vertex AI Orchid Ranking 2.1",
        " or Vertex AI Orchid Ranking 2.1",
        " for Enterprise plans and Vertex AI Orchid Ranking 2.1",
    ],
)
def test_ambiguous_multiple_sections_without_specialized_receipt(edition, suffix):
    desk, journal = edition
    register(desk, "gcp")
    joint = LEAD.replace(" is now", suffix + " is now")
    texts = [LEAD, joint]
    if "Ranking" in suffix:
        texts.append("Vertex AI Orchid Ranking 2.1 is now generally available.")
    journal.runs.get.return_value = announcements(*texts)
    metrics = {}
    assert updates.collect(desk, DAY, journal, [], metrics=metrics) == ([], {}, {"gcp": len(texts)})
    assert metrics["bulletin_overlap_held"] == len(texts)


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("condition", ["", " for Enterprise plans"])
def test_individual_models_match_joint_history_in_either_direction(edition, reverse, condition):
    desk, journal = edition
    register(desk, "gcp")
    joint = LEAD.replace(" is now", condition + " and Vertex AI Orchid Ranking 2.1 are now")
    single = "Vertex AI Orchid Ranking 2.1 is now generally available."
    old, new = (joint, single) if reverse else (single, joint)
    pair = overlap.signature(str(YESTERDAY), ["AI Console", "Feature " + old])
    desk.store.commit(
        dict(
            pk="NEWS",
            sk="prior",
            state="PUBLISHED",
            grant=desk.permit.grant,
            due=str(YESTERDAY),
            release=dict(rights=dict(bulletin="gcp", availability=list(pair))),
        )
    )
    journal.runs.get.return_value = announcements(new)
    metrics = {}
    assert updates.collect(desk, DAY, journal, [], metrics=metrics) == ([], {}, {"gcp": 1})
    assert metrics["bulletin_overlap_held"] == 1


def test_unsupported_lead_in_cannot_identify_an_announcement(edition):
    desk, journal = edition
    register(desk, "gcp")
    text = "We are excited to announce the " + OTHER
    journal.runs.get.return_value = announcements(text, text.replace("Search", "Ranking"))
    assert len(updates.collect(desk, DAY, journal, [])[0]) == 2


@pytest.mark.parametrize(
    "condition",
    [
        " for Enterprise and Business plans",
        " in us-central1 and europe-west4",
        " for Enterprise or Business plans",
    ],
)
@pytest.mark.parametrize("same", [True, False])
def test_condition_lists_do_not_link_separate_products(edition, condition, same):
    desk, journal = edition
    register(desk, "gcp")
    scoped = LEAD.replace(" is now", condition + " is now")
    journal.runs.get.return_value = announcements(
        scoped, LEAD if same else scoped.replace("Search", "Ranking")
    )
    metrics = {}
    events, _, _ = updates.collect(desk, DAY, journal, [], metrics=metrics)
    assert len(events) == (0 if same else 2)
    assert metrics["bulletin_overlap_held"] == (2 if same else 0)


@pytest.mark.parametrize("prior", [True, False])
def test_later_launch_in_section_uses_its_own_stage(edition, prior):
    desk, journal = edition
    register(desk, "gcp")
    second = LEAD.replace("Search", "Ranking").replace("generally available", "in public preview")
    mixed = LEAD + " " + second
    if prior:
        pair = overlap.signature(str(YESTERDAY), ["AI Console", "Feature " + mixed])
        desk.store.commit(
            dict(
                pk="NEWS",
                sk="prior",
                state="PUBLISHED",
                grant=desk.permit.grant,
                due=str(YESTERDAY),
                release=dict(rights=dict(bulletin="gcp", availability=list(pair))),
            )
        )
        journal.runs.get.return_value = announcements(second)
    else:
        journal.runs.get.return_value = announcements(mixed, second)
    metrics = {}
    events, _, _ = updates.collect(desk, DAY, journal, [], metrics=metrics)
    assert not events and metrics["bulletin_overlap_held"] == (1 if prior else 2)
