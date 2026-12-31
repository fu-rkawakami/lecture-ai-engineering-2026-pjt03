"""Publisher evidence and check budgets using synthetic Atom and local mocks only."""

import json
from datetime import timedelta
from unittest.mock import Mock

import pytest
from test_cloud_notes import ANNOUNCED, DAY, FEATURE, NOW, feed
from test_early_operations import isolated as isolated
from test_operations import env as env
from test_operations import mock_services
from test_operations_cloud import job as job
from test_operations_cloud import register

from pjt03.adapters import models
from pjt03.daily.desk import minute
from pjt03.discovery import cloud_notes as cn
from pjt03.discovery.types import Invalid
from pjt03.operations import cloud_updates
from pjt03.run_control.costs import ROUTES

LIST = """<ul>
<li>Only <strong>registered</strong> customers.</li>
<li>See <a href="https://example.invalid/conditions">limitations</a>.</li>
</ul>"""
HTML = FEATURE.replace("<p>See", LIST + "<p>See")


def test_all_bullets_in_source_order_are_rechecked_without_links():
    data = feed(HTML)
    (item,) = cn.notes(data, DAY, NOW)
    assert item.facts == (
        "Available as gemini-marble in one region.",
        "• Only registered customers.",
        "• See limitations.",
        "See the release guide.",
    )
    assert cn.resolve_note(data, item.product, item.release, ANNOUNCED, NOW)[2] == item.facts
    assert not cn.notes(data, DAY + timedelta(days=3), NOW)


@pytest.mark.parametrize(
    "invalid",
    [
        "<ul/>",
        "<ul>Limitations<li>one</li></ul>",
        "<ul><li>one</li>except for</ul>",
        "<ul><li>one</li></ul>another",
        "<ul hidden='hidden'><li>one</li></ul>",
        "<ul><li hidden='true'>one</li></ul>",
        "<ul><li>one<ul><li>two</li></ul></li></ul>",
        "<ul><li>one<script>two</script></li></ul>",
        "<ul><p>one</p></ul>",
        "<ul><li> </li></ul>",
        "<ul><li>" + "z" * 3200 + "</li></ul>",
    ],
)
def test_invalid_bullet_holds_whole_section_and_keeps_ambiguity(invalid):
    other = FEATURE.replace("Marble", "Stone").replace("marble", "stone")
    bad = HTML.replace(LIST, invalid)
    (only,), held = cn.screen(feed(other + bad + FEATURE), DAY, NOW)
    assert held == 2 and only.product == "Gemini Stone"
    with pytest.raises(Invalid):
        cn.notes(feed(bad), DAY, NOW)


def test_independent_bullets_cannot_bind_tool_to_model():
    html = FEATURE.replace("Marble (GA)", "Marble in CodeMender (Preview)")
    html = html.replace("<p>See", "<ul><li>CodeMender</li><li>gemini-marble</li></ul><p>See")
    with pytest.raises(Invalid):
        cn.notes(feed(html), DAY, NOW)


@pytest.mark.parametrize(
    ("stage", "days", "inputs", "cap"),
    [
        ("check", 1, 12288, 4096),
        ("check", 2, 12288, 8192),
        ("article", 1, 8192, 8192),
        ("article", 2, 8192, 16384),
    ],
)
def test_publisher_limit_matches_reserved_cost_and_actual_request(
    job, monkeypatch, stage, days, inputs, cap
):
    desk, journal = job
    register(desk)
    due = DAY + timedelta(days=days)
    desk.clock.at = minute(due - timedelta(days=1), 18, 3)
    journal.runs.day = due
    journal.runs.get.return_value = feed(HTML)
    (event,), calls = cloud_updates.collect(desk, due, journal)
    sender = calls[event.event_id]
    assert sender.rights["check_cap"] == 8192
    mock_services((desk.store, desk.clock), monkeypatch)
    send = Mock(wraps=models.send_once)
    monkeypatch.setattr(models, "send_once", send)
    sender(event, stage, **({"reference": "test"} if stage == "check" else {"selection": {}}))
    marker = "同じ製品でも提供経路" if stage == "check" else "必ず summary"
    assert (marker in send.call_args.args[1]) == (days == 2)
    assert send.call_count == 1 and send.call_args.args[3] == cap
    facts = json.loads(send.call_args.args[2])["source_data"]["facts"]
    if stage == "check":
        facts = [text for _, text in facts]
    assert facts == list(event.lead.facts)
    (attempt,) = desk.store.query("PROBE#" + due.isoformat(), "TRY#")
    assert attempt["max_output"] == cap
    assert attempt["reserved_micro_usd"] == ROUTES[stage].micros(inputs, cap)
    assert not desk.rows()


def test_budget_for_old_cap_cannot_fund_new_cap(job, monkeypatch):
    from pjt03.daily.calls import Pause
    from pjt03.run_control.costs import PROVIDER_LIMITS

    desk, journal = job
    register(desk)
    due = DAY + timedelta(days=2)
    desk.clock.at = minute(due - timedelta(days=1), 18, 3)
    journal.runs.day = due
    journal.runs.get.return_value = feed(HTML)
    (event,), handlers = cloud_updates.collect(desk, due, journal)
    calls = mock_services((desk.store, desk.clock), monkeypatch)
    provider = ROUTES["check"].provider
    cost = ROUTES["check"].micros(12288, 8192)
    assert cost == 106496
    spent = PROVIDER_LIMITS[provider] - cost + 1
    desk.store.commit(
        dict(
            pk="PROBE_DAY#" + desk.clock.at.date().isoformat(),
            sk="TOTAL",
            limit_micro_usd=desk.permit.limit,
            spent_micro_usd=spent,
            reserved_micro_usd=0,
            providers={provider: dict(spent=spent, reserved=0)},
        )
    )
    with pytest.raises(Pause, match="BUDGET_BLOCKED"):
        handlers[event.event_id](event, "check", reference="test")
    assert not calls
    assert not list(desk.store.query("PROBE#" + due.isoformat(), "TRY#"))


@pytest.mark.parametrize("stage", ["article", "check"])
def test_grounding_counts_towards_input_limit_before_any_send(job, monkeypatch, stage):
    from pjt03.common.config import Hold

    desk, journal = job
    register(desk)
    due = DAY + timedelta(days=2)
    desk.clock.at = minute(due - timedelta(days=1), 18, 3)
    journal.runs.day = due
    journal.runs.get.return_value = feed(HTML)
    (event,), calls = cloud_updates.collect(desk, due, journal)
    sender = calls[event.event_id]
    send = Mock()
    monkeypatch.setattr(models, "send_once", send)
    fields = dict(selection="あ" * 5000)
    if stage == "check":
        fields = dict(sentences=[dict(sentence=0, field="summary", text="あ" * 5000)])
    with pytest.raises(Hold, match="INPUT_TOO_LARGE"):
        sender(event, stage, **fields)
    send.assert_not_called()
    assert not list(desk.store.query("PROBE#" + due.isoformat(), "TRY#"))


def test_only_the_matching_heading_follows_paragraphs_and_bullets():
    integration = HTML.replace("Marble (GA)", "Marble in CodeMender (Public Preview)").replace(
        "Available as", "CodeMender supports"
    )
    data = feed(FEATURE + integration)
    old = cn.notes(data, DAY, NOW)
    base, tool = cn.notes(data, DAY, NOW, include_heading=True)
    assert base.facts == (*old[0].facts, "Gemini Marble (GA)")
    assert tool.facts == (*old[1].facts, "Gemini Marble in CodeMender (Public Preview)")
    assert tool.release == "Preview"
    assert cn.resolve_note(
        data, tool.product, tool.release, ANNOUNCED, NOW, include_heading=True
    ) == (tool.title, tool.when, tool.facts)
    assert "CodeMender" not in str(base.facts)
    assert "(GA)" not in str(tool.facts)


@pytest.mark.parametrize(
    "bad",
    [
        "<h3>Feature</h3><p>Gemini Marble (Preview)</p>",
        HTML.replace("gemini-marble", "gemini-other"),
        HTML.replace("Marble (GA)", "Marble in CodeMender (Preview)"),
        HTML.replace("one region.", "<script>hidden</script>"),
        HTML + HTML,
    ],
)
def test_official_heading_alone_cannot_validate_a_section(bad):
    sibling = FEATURE.replace("Marble", "Stone").replace("marble", "stone")
    (only,), held = cn.screen(feed(bad + sibling), DAY, NOW, include_heading=True)
    assert only.facts[-1] == "Gemini Stone (GA)"
    assert held == bad.count("<h3>")
    with pytest.raises(Invalid):
        cn.notes(feed(bad), DAY, NOW, include_heading=True)


def test_full_evidence_byte_limit_includes_newline_and_heading():
    title = "Gemini Marble (GA)"
    text = "gemini-marble の提供"
    body = text + "x" * (3200 - len((text + "\n" + title).encode()))

    def data(extra):
        return feed(f"<h3>Feature</h3><p>{title}</p><p>{body}{extra}</p>")

    (exact,) = cn.notes(data(""), DAY, NOW, include_heading=True)
    assert exact.facts == (body, title)
    with pytest.raises(Invalid):
        cn.notes(data("x"), DAY, NOW, include_heading=True)
    assert cn.notes(data("x"), DAY, NOW)[0].facts == (body + "x",)


@pytest.mark.parametrize("old_snapshot", [False, True])
def test_same_edition_reopen_binds_original_numbering_version_and_approval(
    job, monkeypatch, old_snapshot
):
    from pjt03.discovery.primary import evidence_hash

    desk, journal = job
    key = register(desk)
    day = DAY + timedelta(days=2)
    desk.clock.at = minute(day - timedelta(days=1), 18, 3)
    journal.runs.day = day
    journal.runs.get.return_value = feed(HTML)
    with monkeypatch.context() as m:
        if old_snapshot:
            m.setattr(cloud_updates, "HEADING_EDITION", day + timedelta(days=1))
        (event,), calls = cloud_updates.collect(desk, day, journal)
    sender = calls[event.event_id]
    (legacy,) = cn.notes(feed(HTML), day, desk.now())
    expected = legacy.facts if old_snapshot else (*legacy.facts, legacy.title)
    assert event.lead.facts == expected
    assert event.lead.description_hash == evidence_hash(expected)
    marker = desk.store.get("CLOUD_NOTES", day.isoformat())
    (row,) = desk.store.get("CACHE", marker["snapshot"])["rows"]
    assert row["facts"] == list(expected)
    assert row["rights"] == sender.rights
    rule = desk.store.get("SETUP", "READY")["feed_rules"][key]
    alternate = (*expected, legacy.title) if old_snapshot else legacy.facts
    other_auth, other = cloud_updates._event(key, rule, day, dict(row, facts=alternate))
    assert other.event_id == event.event_id
    assert other.lead.version != event.lead.version
    assert other_auth.fingerprint != sender.rights["approval"]
    (restored,), resumed = cloud_updates.collect(desk, day, journal)
    assert restored == event
    assert resumed[event.event_id].rights == sender.rights
    resumed[event.event_id].guard(event)
    assert journal.runs.get.call_count == 1
