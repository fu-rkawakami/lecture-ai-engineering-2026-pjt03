"""Owner-only Google release notes. The public endpoint is never called in these tests."""

from datetime import timedelta
from unittest.mock import Mock

import pytest
from test_cloud_notes import DAY, FEATURE, feed
from test_early_operations import isolated as isolated
from test_operations import env as env

from pjt03.adapters.dynamo import Conflict
from pjt03.common.clock import millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.daily import early
from pjt03.daily.desk import Desk, minute
from pjt03.discovery import cloud_notes as cloud
from pjt03.discovery.types import Invalid
from pjt03.operations import cloud_updates as updates
from pjt03.operations import discovery, feed_rules, runtime


@pytest.fixture
def job(isolated):
    store, clock = isolated
    binding = store.get("SETUP", "READY")
    discovery.configure(
        binding,
        dict(
            routes=["durability"],
            metadata=True,
            search_bounds_verified=False,
            policy_id="test",
            min_interval_s=300,
            until=millis(early.STOP),
        ),
    )
    store.commit(binding)
    permit = runtime.active(store, clock.at)
    desk = Desk(store, clock, permit)
    journal = discovery._journal(store, clock, DAY, permit, binding["discovery_plan"])
    journal.runs.get = Mock(return_value=feed())
    clock.at = minute(DAY - timedelta(days=1), 17, 15)
    return desk, journal


def register(desk, **changes):
    rule = dict(
        updates.SCOPE,
        interval=60,
        until=early.LAST.date().isoformat(),
        action="add",
        confirmed=True,
    )
    rule.update(changes)
    feed_rules.manage(desk.store, desk.clock, rule)
    (key,) = desk.store.get("SETUP", "READY")["feed_rules"]
    return key


def remove(desk, key):
    feed_rules.manage(desk.store, desk.clock, dict(action="remove", id=key))


def test_approved_feature_can_resume_but_not_after_withdrawal(job):
    desk, journal = job
    key = register(desk)
    desk.clock.advance(3600)
    (event,), calls = updates.collect(desk, DAY, journal)
    handler = calls[event.event_id]
    handler.guard(event)
    assert handler.rights["rule_id"] == key
    assert handler.rights["event"] == event.event_id
    assert handler.rights["version"] == event.lead.version
    assert handler.rights["license"] == cloud.LICENSE
    assert handler.rights["review_until"] == millis(minute(DAY, 7, 15)) // 1000
    assert handler.request(event, "select", {})[1].find(b"gemini-marble") >= 0
    assert not desk.store.get("NEWS", event.event_id)
    desk.clock.advance(900)
    metrics = {}
    (again,), resumed = updates.collect(desk, DAY, journal, metrics=metrics)
    assert metrics == {"cloud_obtained": 1, "cloud_held": 0}
    assert event == again
    assert resumed[event.event_id].rights == handler.rights
    journal.runs.get.assert_called_once_with(cloud.FEED, (cloud.FEED,), kind="rss")
    remove(desk, key)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        resumed[event.event_id].guard(event)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        updates.collect(desk, DAY, journal)


def test_unapproved_or_late_feed_does_not_fetch(job):
    desk, journal = job
    assert updates.collect(desk, DAY, journal) == ([], {})
    desk.clock.advance(3600)
    register(desk)
    assert updates.collect(desk, DAY, journal) == ([], {})
    journal.runs.get.assert_not_called()


def test_replay_rejects_modified_cache(job):
    desk, journal = job
    register(desk)
    desk.clock.advance(3600)
    updates.collect(desk, DAY, journal)
    cached = desk.store.get("CACHE", f"CLOUD_NOTES#{DAY}")
    cached["rows"][0]["facts"] = ["Unverified content."]
    desk.store.commit(cached)
    metrics = {}
    with pytest.raises(Hold, match="EVIDENCE_CHANGED"):
        updates.collect(desk, DAY, journal, metrics=metrics)
    assert metrics == {"cloud_obtained": 1, "cloud_held": 0}
    assert journal.runs.get.call_count == 1


def test_rejects_withdrawal_during_fetch(job):
    desk, journal = job
    key = register(desk)
    desk.clock.advance(3600)

    def revoke(*args, **kwargs):
        remove(desk, key)
        return feed()

    journal.runs.get.side_effect = revoke
    with pytest.raises((Hold, Conflict)):
        updates.collect(desk, DAY, journal)
    assert not desk.store.get("CACHE", f"CLOUD_NOTES#{DAY}")
    assert not desk.store.get("SETUP", "READY")["primary_approvals"]


def test_ambiguous_response_cannot_retry_or_grant(job):
    desk, journal = job
    register(desk)
    desk.clock.advance(3600)
    journal.runs.get.return_value = feed(FEATURE + FEATURE)
    with pytest.raises(Invalid):
        updates.collect(desk, DAY, journal)
    with pytest.raises(Hold, match="CLOUD_UNCONFIRMED"):
        updates.collect(desk, DAY, journal)
    assert not desk.store.get("SETUP", "READY")["primary_approvals"]
    assert journal.runs.get.call_count == 1


def test_separate_identities_on_one_page(job):
    desk, journal = job
    register(desk)
    desk.clock.advance(3600)
    journal.runs.get.return_value = feed(
        FEATURE + FEATURE.replace("Marble", "Stone").replace("marble", "stone")
    )
    events, calls = updates.collect(desk, DAY, journal)
    assert len(events) == len(calls) == 2
    assert len({e.event_id for e in events}) == 2
    for e in events:
        calls[e.event_id].guard(e)
    with pytest.raises(Hold):
        calls[events[0].event_id].validate(events[1], desk.now())


def test_recovery_target_is_not_submitted_again_at_night(job):
    desk, journal = job
    desk.clock.at = minute(DAY, 10)
    register(desk)
    issue = DAY + timedelta(days=1)
    journal.runs.day = issue
    target = FEATURE.replace("Marble", "Helium").replace("marble", "helium")
    journal.runs.get.return_value = feed(target + FEATURE)
    (event,), _ = updates.collect(desk, issue, journal, recovery_title="Gemini Helium (GA)")
    assert event.lead.title == "Gemini Helium (GA)"
    desk.clock.at = minute(DAY, 18, 3)
    (other,), _ = updates.collect(desk, issue, journal)
    assert other.lead.title == "Gemini Marble (GA)"
    assert len(desk.store.get("SETUP", "READY")["primary_approvals"]) == 2


@pytest.mark.parametrize("case", ["pass", "stale", "revoked", "unverified", "changed", "rewrite"])
def test_editor_proposal_requires_independent_check(job, isolated, monkeypatch, case):
    import json

    from test_operations import mock_services

    from pjt03.editorial.selection import ROOT
    from pjt03.operations.worker import execute

    desk, journal = job
    store, clock = isolated
    calls = mock_services(isolated, monkeypatch)
    sample = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_text())[0]
    facts = sample["facts"]
    clock.at = minute(DAY, 10)
    key = register(desk)
    due = DAY + timedelta(days=1)
    source = (DAY - timedelta(days=1)).isoformat()
    journal.runs.day = due
    journal.runs.get.return_value = feed(
        FEATURE.replace("in one region.", "in one region. " + facts[0]).replace(
            "See ", facts[1] + " See "
        )
    )
    (event,), _ = updates.collect(desk, due, journal, recovery_title="Gemini Marble (GA)")
    old = dict(
        pk="RECOVERY_RUN",
        sk=source,
        state="DONE",
        grant=desk.permit.grant,
        due=due.isoformat(),
        products=[dict(event_id=event.event_id, state="EXCLUDED", reason="NOT_RELEVANT")],
    )
    data = dict(
        pk="CACHE",
        sk="EDITOR_PROPOSAL#" + source,
        event_id=event.event_id,
        grant=desk.permit.grant,
        checksum=store.get("CLOUD_RECOVERY", due.isoformat())["checksum"],
        due=due.isoformat(),
        expires_at=millis(clock.at) // 1000 + 3600,
        selection=sample["responses"]["select"],
        article=sample["responses"]["article"],
    )
    if case == "stale":
        data["checksum"] = "bad"
    if case == "revoked":
        remove(desk, key)
    if case == "unverified":
        data["article"]["summary"] += "全員が無料で利用できる。"
    store.commit(old, data)

    expected = digest(encoded(data))
    if case == "changed":
        data["article"]["title"] = "差し替えた記事"
        store.commit(data)

    def run():
        return execute(
            store, clock, dict(action="check_nomination", proposal_hash=expected), lane="job"
        )

    if case in ("stale", "revoked", "changed"):
        with pytest.raises(Hold):
            run()
        assert not calls
        return
    result = run()
    assert run() == dict(state="DUPLICATE")
    assert store.get(old["pk"], source) == old
    assert calls.count("check") == 1 and "select" not in calls and "article" not in calls
    if case == "rewrite":
        from test_daily_followup import change_title
        from test_operator_quality import save

        from pjt03.daily.followup import follow_up

        (first,) = desk.admin()
        save(isolated, first, "reject", human="error")
        (rejected,) = desk.admin()
        save(isolated, rejected, "rewrite", human="unknown")
        (queued,) = desk.rows()
        assert queued["state"] == "REWRITE"
        clock.at = minute(DAY, 16, 15)
        store.commit(
            dict(
                pk="NIGHT",
                sk=due.isoformat(),
                state="WAITING",
                reason="AWAITING_PRIMARY",
                retry_at=millis(minute(DAY, 18, 3)),
                grant=desk.permit.grant,
            )
        )
        change_title(monkeypatch)
        assert follow_up(desk, due) == dict(state="READY")
        (revised,) = desk.admin()
        assert revised["edition"] == 2 and revised["previous"]["title"] == first["title"]
        assert calls.count("article") == 1 and calls.count("check") == 2
        assert journal.runs.get.call_count == 1
        assert not follow_up(desk, due)
        assert not desk.listing()[0]
        return
    if case == "pass":
        assert result["state"] == "DRAFT", result
        assert [r["state"] for r in desk.rows()] == ["READY"]
        marker = store.get("CLOUD_RECOVERY", due.isoformat())
        choice = updates.scope(store.get("SETUP", "READY"), due)
        assert not updates._resume(desk, due, *choice, marker)[0]
        assert updates._resume(desk, due, *choice, marker, comparison=True)[0] == [event]
        remove(desk, key)
        with pytest.raises(Hold):
            updates._resume(desk, due, *choice, marker, comparison=True)
    else:
        assert result["state"] == "HELD" and not desk.rows()


def test_extension_follows_current_feed_grant(job):
    from pjt03.daily.retention import _can_extend

    desk, journal = job
    desk.clock.at = minute(DAY, 10)
    key = register(desk)
    due = DAY + timedelta(days=1)
    journal.runs.day = due
    (event,), calls = updates.collect(desk, due, journal, recovery_title="Gemini Marble (GA)")
    rights = calls[event.event_id].rights
    limit = rights["review_until"] + 86400
    assert rights["carry_until"] == limit
    row = dict(grant=desk.permit.grant, release=dict(rights=rights))
    assert _can_extend(desk.store, row, limit)
    remove(desk, key)
    assert not _can_extend(desk.store, row, limit)


def test_isolated_rejection_does_not_contaminate_other_sections(job):
    desk, journal = job
    register(desk)
    desk.clock.advance(3600)
    bad = (
        FEATURE.replace("Marble", "Stone").replace("marble", "stone") + "<p hidden='true'>skip</p>"
    )
    journal.runs.get.return_value = feed(bad + FEATURE)
    (event,), calls = updates.collect(desk, DAY, journal)
    assert event.lead.title == "Gemini Marble (GA)"
    marker = desk.store.get("CLOUD_NOTES", DAY.isoformat())
    assert marker["matched"] == marker["held"] == 1
    cached = desk.store.get("CACHE", marker["snapshot"])
    assert b"stone" not in encoded(cached).lower()
    assert b"stone" not in calls[event.event_id].request(event, "select", {})[1].lower()
    assert len(desk.store.get("SETUP", "READY")["primary_approvals"]) == 1
    journal.runs.get.assert_called_once_with(cloud.FEED, (cloud.FEED,), kind="rss")


@pytest.mark.parametrize("permitted", [True, False])
def test_terminal_paper_failure_does_not_skip_an_independently_approved_feed(
    job, isolated, monkeypatch, permitted
):
    import json

    from test_discovery_pipeline import CURVE, DATA, RELEASE
    from test_operations import call, mock_services, wake

    from pjt03.daily.harvest import HarvestError
    from pjt03.editorial.selection import ROOT

    desk, _ = job
    desk.clock.at = minute(DAY - timedelta(days=1), 16)
    if permitted:
        register(desk)
    calls = mock_services(isolated, monkeypatch)
    rss = Mock(side_effect=HarvestError("INVALID_FEED"))
    monkeypatch.setattr("pjt03.daily.jobs.collect", rss)
    sample = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_text())[0]
    notes = feed(
        FEATURE.replace("in one region.", "in one region. " + sample["facts"][0]).replace(
            "See ", sample["facts"][1] + " See "
        )
    )
    old = encoded(dict(DATA, data_through="2026-12-18", releases=[dict(RELEASE, day="2026-11-01")]))
    get = Mock(side_effect=lambda url, allowed, **kw: {CURVE: old, cloud.FEED: notes}[url])
    monkeypatch.setattr(discovery, "safe_get", get)
    assert wake(isolated) == ("WAITING" if permitted else "FAILED")
    assert not calls and get.call_count == 1
    assert not call(isolated, "admin/discovery")["items"]
    if permitted:
        desk.clock.at = minute(DAY - timedelta(days=1), 18, 3)
        assert wake(isolated) == "PARTIAL"
        assert desk.store.get("NIGHT", DAY.isoformat())["reason"] == "INVALID_FEED"
        assert calls == ["select", "article", "check", "question"]
        assert get.call_count == 2 and rss.call_count == 1
        get.assert_called_with(cloud.FEED, (cloud.FEED,), kind="rss")
        (draft,) = call(isolated, "admin/desk")["articles"]
        assert draft["release_granted"] and not call(isolated, "v1/news")["items"]


@pytest.mark.parametrize(
    ("label", "stage"), [("General Availability", "GA"), ("Public Preview", "Preview")]
)
def test_aliases_keep_stage_identity_and_raw_evidence(job, label, stage):
    desk, journal = job
    register(desk)
    desk.clock.advance(3600)
    title = f"Gemini Marble ({label})"
    alternate = FEATURE.replace("(GA)", f"({label})")
    journal.runs.get.return_value = feed(alternate)
    (event,), calls = updates.collect(desk, DAY, journal)
    calls[event.event_id].guard(event)
    assert event.lead.title == title
    assert event.lead.announcement.release == stage
    canonical = f"Gemini Marble ({stage})"
    assert event.event_id == digest(encoded([cloud.PAGE, "2026-12-18", canonical]))
    with pytest.raises(Invalid):
        cloud.notes(feed(alternate + FEATURE.replace("(GA)", f"({stage})")), DAY, desk.now())


@pytest.mark.parametrize("stage", ["Preview", "GA"])
def test_tool_preview_and_model_launch_are_distinct_and_scoped(job, stage):
    desk, journal = job
    register(desk)
    desk.clock.advance(3600)
    integration = FEATURE.replace("(GA)", "in CodeMender (Preview)").replace(
        "Available as", "CodeMender supports"
    )
    journal.runs.get.return_value = feed(FEATURE.replace("(GA)", f"({stage})") + integration)
    events, calls = updates.collect(desk, DAY, journal)
    assert len(events) == len(calls) == 2
    base, tool = events
    assert base.lead.title == f"Gemini Marble ({stage})"
    assert tool.lead.title == "Gemini Marble in CodeMender (Preview)"
    assert tool.lead.announcement.release == "Preview"
    assert all("CodeMender" not in f for f in base.lead.facts)
    for event in events:
        calls[event.event_id].guard(event)
    assert updates.collect(desk, DAY, journal)[0] == events
    assert journal.runs.get.call_count == 1


def _fresh_product(job, isolated, monkeypatch, release_day, *, markup=FEATURE):
    """Full fixture edition with an empty paper route and one fresh product release."""
    import json

    from test_discovery_pipeline import CURVE, DATA, RELEASE
    from test_operations import mock_services

    from pjt03.daily.harvest import HarvestError
    from pjt03.editorial.selection import ROOT

    day = DAY.replace(day=release_day) + timedelta(days=1)
    desk, _ = job
    desk.clock.at = minute(day - timedelta(days=1), 16)
    register(desk)
    calls = mock_services(isolated, monkeypatch)
    monkeypatch.setattr("pjt03.daily.jobs.collect", Mock(side_effect=HarvestError("INVALID_FEED")))
    sample = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_text())[0]
    notes = (
        feed(
            markup.replace("in one region.", "in one region. " + sample["facts"][0]).replace(
                "See ", sample["facts"][1] + " See "
            )
        )
        .replace(b"December 18", f"December {release_day}".encode())
        .replace(b"December_18", f"December_{release_day}".encode())
        .replace(b"2026-12-18", f"2026-12-{release_day}".encode())
    )
    old = encoded(
        dict(
            DATA, data_through=f"2026-12-{release_day}", releases=[dict(RELEASE, day="2026-11-01")]
        )
    )
    get = Mock(side_effect=lambda url, allowed, **kw: {CURVE: old, cloud.FEED: notes}[url])
    monkeypatch.setattr(discovery, "safe_get", get)
    return desk, day, calls, get


@pytest.mark.parametrize("held,release_day", [(False, 20), (True, 20), (False, 23), (True, 23)])
def test_issue_with_heading_multiple_findings_and_one_repair(
    job, isolated, monkeypatch, held, release_day
):
    import json

    from test_operations import call, wake

    from pjt03.adapters import models

    desk, day, calls, get = _fresh_product(job, isolated, monkeypatch, release_day)
    send = models.send_once
    payloads = []

    def scripted(route, instruction, data, *args, **kwargs):
        reply = send(route, instruction, data, *args, **kwargs)
        stage = calls[-1]
        payload = json.loads(data)
        payloads.append(payload)
        result = json.loads(reply.body["text"])
        if stage == "article" and "repair_request" in payload:
            result["title"] += "の検証"
        if stage == "check":
            assert ("理由を短くしても" in instruction) == (release_day == 23)
            if calls.count("check") == 1:
                result["claims"][0].update(verdict="不足", reason="見出しの対象を確認")
                result["claims"][3].update(verdict="不足", reason="国内向けの根拠なし")
            elif held:
                result["claims"][3].update(verdict="不足", reason="条件が不明")
        reply.body["text"] = json.dumps(result, ensure_ascii=False)
        return reply

    monkeypatch.setattr(models, "send_once", scripted)
    assert wake(isolated) == "WAITING"
    desk.clock.at = minute(day - timedelta(days=1), 18, 3)
    assert wake(isolated) == "PARTIAL"
    assert calls == ["select", "article", "check", "article", "check"] + (
        [] if held else ["question"]
    )
    assert all(req["source_data"] == payloads[0]["source_data"] for req in payloads)
    assert len(payloads[3]["repair_request"]["other_findings"]) == 1
    night = desk.store.get("NIGHT", day.isoformat())
    assert night["repair_comparison"] == dict(
        pairs=1, resolved=2 - int(held), persisting=int(held), added=0
    )
    (draft,) = call(isolated, "admin/desk")["articles"]
    assert draft["state"] == ("HELD" if held else "READY")
    assert draft["facts"][-1] == "Gemini Marble (GA)"
    assert not call(isolated, "v1/news")["items"]
    if held:
        from test_release_edit import edit

        monkeypatch.setattr(models, "send_once", send)
        edit(isolated, draft, title=draft["title"].removesuffix("の検証"))
        desk.clock.advance(900)
        wake(isolated)
        (verified,) = call(isolated, "admin/desk")["articles"]
        assert verified["state"] == "READY" and verified["id"] != draft["id"]
        assert verified["facts"] == draft["facts"]
        assert calls[-1] == "check" and calls.count("check") == 3
        assert not call(isolated, "v1/news")["items"]


@pytest.mark.parametrize("stage,cap", [("article", 16384), ("check", 8192)])
def test_truncated_product_survives_resume(job, isolated, monkeypatch, stage, cap):
    from test_operations import call, wake

    from pjt03.adapters import models
    from pjt03.daily import jobs
    from pjt03.run_control.costs import Usage

    desk, day, calls, _ = _fresh_product(job, isolated, monkeypatch, 23)
    decode = models.decode_reply
    edit = jobs.edit_events

    def truncated(route, reply):
        if calls[-1] == stage:
            return '{"unfinished":', Usage(100, 30, cap - 30, 0, 0)
        return decode(route, reply)

    def pause(*args, **kwargs):
        edit(*args, **kwargs)
        raise jobs.Pause("TIME_SLICE")

    monkeypatch.setattr(models, "decode_reply", truncated)
    assert wake(isolated) == "WAITING"
    desk.clock.at = minute(day - timedelta(days=1), 18, 3)
    monkeypatch.setattr(jobs, "edit_events", pause)
    assert wake(isolated) == "WAITING"
    monkeypatch.setattr(jobs, "edit_events", edit)
    desk.clock.advance(900)
    assert wake(isolated) == "PARTIAL"
    assert calls == ["select", "article"] + (["check"] if stage == "check" else [])
    night = desk.store.get("NIGHT", day.isoformat())
    key = "check_error_counts" if stage == "check" else "generation_counts"
    assert night[key] == {stage.upper() + "_OUTPUT_LIMIT": 1}
    assert not night["pipeline"]["judge_hold"]
    assert not call(isolated, "admin/desk")["articles"]
    label = "照合の出力上限" if stage == "check" else "原稿生成の出力上限"
    assert label in str(call(isolated, "admin/discovery"))


def garden_job(job, *, extra=False):
    from test_cloud_notes import garden

    desk, _ = job
    due = DAY + timedelta(days=4)
    key = register(desk)
    desk.clock.at = minute(due - timedelta(days=1), 21)
    binding = desk.store.get("SETUP", "READY")
    binding["garden_grant"] = updates.garden_grant(key, desk.permit.grant)
    if extra:
        desk.store.commit(
            dict(pk="NIGHT", sk=str(due), state="DONE", received=0, grant=desk.permit.grant)
        )
        desk.store.commit(
            dict(
                pk="CLOUD_NOTES",
                sk=str(due),
                state="DONE",
                matched=0,
                grant=desk.permit.grant,
                rule=key,
            )
        )
        binding["garden_supplement"] = dict(
            due=str(due),
            rule=key,
            grant=desk.permit.grant,
            ids=[updates.note_id("Claude Opus 8.7", "GA", "2026-12-21")],
        )
    desk.store.commit(binding)
    journal = discovery._journal(
        desk.store, desk.clock, due, desk.permit, binding["discovery_plan"]
    )
    journal.runs.get = Mock(return_value=feed(garden()).replace(b"18", b"21"))
    return desk, due, journal


def test_garden_owner_grant_expires_and_revocation_blocks_cached_draft(job):
    desk, due, journal = garden_job(job)
    binding = desk.store.get("SETUP", "READY")
    key = binding["garden_grant"]["rule"]
    assert not updates.garden_enabled(binding, key, due - timedelta(days=1))
    assert not updates.garden_enabled(binding, key, early.STOP.date())
    assert not updates.garden_enabled(binding, "other", due)
    (event,), calls = updates.collect(desk, due, journal)
    calls[event.event_id].guard(event)
    assert b"claude-opus-8-7" in calls[event.event_id].request(event, "select", {})[1]
    binding = desk.store.get("SETUP", "READY")
    del binding["garden_grant"]
    desk.store.commit(binding)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        calls[event.event_id].guard(event)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        updates.collect(desk, due, journal)
    assert journal.runs.get.call_count == 1


def test_garden_supplement_preserves_empty_issue_and_never_retries(job, monkeypatch):
    from pjt03.editorial import paper_pilot

    desk, due, journal = garden_job(job, extra=True)
    store = desk.store
    before = [store.get(pk, str(due)) for pk in ("NIGHT", "CLOUD_NOTES")]
    monkeypatch.setattr(discovery, "_journal", lambda *args: journal)

    def edit(events, *args, **kwargs):
        (event,) = events
        assert event.lead.announcement.product == "Claude Opus 8.7"
        return [dict(event_id=event.event_id, status="HELD", reason="OFF_TOPIC")]

    monkeypatch.setattr(paper_pilot, "edit_events", edit)
    result = updates.supplement_garden(store, desk.clock, desk.permit)
    assert result["outcomes"][0]["status"] == "HELD"
    assert updates.supplement_garden(store, desk.clock, desk.permit)["state"] == "DUPLICATE"
    assert before == [store.get(pk, str(due)) for pk in ("NIGHT", "CLOUD_NOTES")]
    assert journal.runs.get.call_count == 1
    assert not desk.rows()


def test_supplement_without_empty_selection_or_exact_scope_cannot_send(job):
    desk, due, journal = garden_job(job)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        updates.collect(desk, due, journal, supplement=True)
    journal.runs.get.assert_not_called()


def test_supplement_rejects_unapproved_sibling_before_any_model_call(job):
    from test_cloud_notes import garden

    desk, due, journal = garden_job(job, extra=True)
    journal.runs.get.return_value = feed(garden() + garden("Sonnet")).replace(b"18", b"21")
    with pytest.raises(Hold, match="EVIDENCE_CHANGED"):
        updates.collect(desk, due, journal, supplement=True)
    assert not desk.store.get("CACHE", f"CLOUD_RECOVERY#{due}")
    assert not desk.rows()


def test_garden_owner_job_reads_only_pinned_feed_and_runs_once(job, isolated, monkeypatch):
    from test_operations import mock_services

    from pjt03.operations.worker import execute

    desk, due, journal = garden_job(job, extra=True)
    services = mock_services(isolated, monkeypatch)
    monkeypatch.setattr(discovery, "safe_get", journal.runs.get)
    request = {"action": "supplement_garden"}
    with pytest.raises(ValueError):
        execute(desk.store, desk.clock, dict(request, url=cloud.FEED), lane="job")
    result = execute(desk.store, desk.clock, request, lane="job")
    assert result["state"] == "DONE"
    assert len(result["outcomes"]) == 1
    assert execute(desk.store, desk.clock, request, lane="job") == {"state": "DUPLICATE"}
    assert services.count("select") == 1 and services.count("article") >= 1
    assert services.count("check") >= 1
    journal.runs.get.assert_called_once_with(cloud.FEED, (cloud.FEED,), kind="rss")
    assert not desk.store.get("ISSUE", str(due))
    assert all(row["state"] == "READY" for row in desk.rows())


def test_only_an_explicit_speed_control_supplies_a_k11_comparison(job, monkeypatch):
    from dataclasses import replace

    from pjt03.daily.calls import Calls
    from pjt03.editorial.paper_pilot import checked_selection
    from pjt03.editorial.selection import Hold as SelectionHold

    desk, due, journal = garden_job(job)
    (event,), handlers = updates.collect(desk, due, journal)
    handler = handlers[event.event_id]
    excluded = dict(
        primary=None,
        related=[],
        topic=None,
        relation=None,
        strength="該当なし",
        reason="実際の性能差は分からない。",
        evidence=None,
        condition=None,
        deadline=None,
        deadline_evidence=None,
        nearest_topic="K11",
        proximity="低",
    )
    monkeypatch.setattr(Calls, "__call__", lambda *a, **kw: excluded)
    decision = handler(event, "select")
    assert checked_selection(event, decision).included
    assert (decision["topic"], decision["primary"], decision["strength"]) == ("K11", 10, "中")
    assert handler.mode_review and excluded["strength"] == "該当なし"
    plain = replace(event.lead, facts=("Available in Model Garden.",))
    assert updates.mode_selection(replace(event, stories=(plain,))) is None
    assert updates.mode_selection(replace(event, routes=("web_search",))) is None
    monkeypatch.setattr(Calls, "__call__", lambda *a, **kw: {})
    with pytest.raises(SelectionHold):
        handler(event, "select")


def test_review_modes_reuses_evidence_and_never_repeats_selection(job, isolated, monkeypatch):
    from test_operations import mock_services

    from pjt03.operations.worker import execute

    desk, due, journal = garden_job(job, extra=True)
    store = desk.store
    (event,), _ = updates.collect(desk, due, journal, supplement=True)
    original = dict(
        state="DONE",
        outcomes=[dict(event_id=event.event_id, status="EXCLUDED", reason="NOT_RELEVANT")],
    )
    receipt = store.get("CLOUD_RECOVERY", str(due))
    receipt["supplement"] = original
    store.commit(receipt)
    calls = mock_services(isolated, monkeypatch)
    request = {"action": "review_garden_modes"}
    result = execute(store, desk.clock, request, lane="job")
    assert result["state"] == "DONE"
    assert "article" in calls and "check" in calls and "select" not in calls
    assert execute(store, desk.clock, request, lane="job") == dict(state="DUPLICATE")
    assert store.get("CLOUD_RECOVERY", str(due))["supplement"] == original
    assert journal.runs.get.call_count == 1
    assert not store.get("ISSUE", str(due))


@pytest.mark.parametrize("inline", [True, False])
@pytest.mark.parametrize("reflow", [True, False])
def test_offer_through_initial_desk_with_no_papers(job, isolated, monkeypatch, inline, reflow):
    from test_operations import call, wake

    from pjt03.daily import supply

    markup = (
        """<h3>Feature</h3><p>Gemini Marble (gemini-marble) is available in
        General Availability (GA) on the Gemini platform.</p>
        <p>Gemini Marble supports a new tool in one region.</p><p>See the guide.</p>"""
        if inline
        else """<h3>Feature</h3><p>Decisions API and Gemini Marble (Preview)</p>
        <p>The Decisions API and Gemini Marble (gemini-marble) are available in
        Preview on the Gemini platform. Only in one region.</p><p>See the guide.</p>"""
    )
    if reflow:
        if inline:
            markup = markup.replace(
                "</p>\n        <p>Gemini Marble supports", " Gemini Marble supports"
            )
            assert markup.count("<p>") == 2
        else:
            markup = markup.replace(
                "<p>See the guide.</p>",
                "<ul><li><p>See the guide.</p><p>Trial regions only.</p></li></ul>",
            )
    desk, day, calls, get = _fresh_product(job, isolated, monkeypatch, 23, markup=markup)
    if inline:
        # The model and scope lead the evidence in this format. The fixture's
        # two test facts move from positions 0,1 to 1,2 in both model replies.
        import json

        from pjt03.adapters import models

        send = models.send_once

        def cite_source(*args, **kwargs):
            reply = send(*args, **kwargs)
            result = json.loads(reply.body["text"])
            if calls[-1] == "select":
                result.update(evidence=1, condition=2)
            elif calls[-1] == "check":
                for claim in result["claims"]:
                    claim["evidence"] = [index + 1 for index in claim["evidence"]]
            reply.body["text"] = json.dumps(result, ensure_ascii=False)
            return reply

        monkeypatch.setattr(models, "send_once", cite_source)
    assert wake(isolated) == "WAITING"
    desk.clock.at = minute(day - timedelta(days=1), 18, 3)
    assert wake(isolated) == "PARTIAL"
    assert calls == ["select", "article", "check", "question"]
    (draft,) = call(isolated, "admin/desk")["articles"]
    assert draft["state"] == "READY"
    scope, accuracy, questions = (
        draft["facts"] if inline else [draft["facts"][i] for i in (2, 0, 1)]
    )
    assert ("General Availability (GA)" if inline else "Decisions API") in scope
    assert "in one region." in accuracy and "76%" in accuracy
    assert "support tickets" in questions
    if not inline and reflow:
        assert questions.endswith("Trial regions only.")
    night = desk.store.get("NIGHT", day.isoformat())
    assert supply.measured(night) == dict(papers=0, products=1, assisted=0)
    assert draft["discovery_source_ids"] == ["cloud_notes"]
    assert night["source_reached"] == {"cloud_notes": 1}
    assert night["source_outcomes"]["cloud_notes"]["count"] == 1
    assert not call(isolated, "v1/news")["items"]
    assert sum(c.args[0] == cloud.FEED for c in get.call_args_list) == 1


def test_cloud_unreserved_does_not_fetch(job, monkeypatch):
    desk, journal = job
    register(desk)
    desk.clock.advance(3600)
    monkeypatch.setattr(journal, "reserve_endpoint", lambda *a, **kw: False)
    metrics = {}
    with pytest.raises(Hold, match="INTERVAL"):
        updates.collect(desk, DAY, journal, metrics=metrics)
    assert metrics == {"cloud_not_run": True}
    journal.runs.get.assert_not_called()
