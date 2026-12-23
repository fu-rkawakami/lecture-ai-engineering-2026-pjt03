"""Build a release event or run an isolated trial. No feed access or storage."""

import re
from collections.abc import Callable
from datetime import date, datetime

from pjt03.common.clock import JST, millis
from pjt03.common.config import Hold, Source
from pjt03.editorial import paper_pilot
from pjt03.editorial.events import Announcement, Event, Story

from .briefs import Brief, RecordDecision, prepare_brief, release_window
from .primary import evidence_hash


def _event(brief: Brief, binding: dict) -> Event:
    item = brief.decision
    rule = binding["record_grants"][item.grant_id]
    day = date.fromisoformat(brief.day)
    # Conservative ordering only. The dataset has no exact time of release.
    earliest, _ = release_window(day, rule.get("zone"))
    start, end = item.change_span
    change = brief.note[start:end].strip()
    facts = tuple(re.split(r"(?<=[.!?。！？]) +", change))
    title = item.model
    if len(brief.members) > 1:
        title = " / ".join(member.decision.model for member in brief.members)
        facts = tuple(
            f"{member.decision.model} — {member.note[slice(*member.decision.change_span)]}"
            for member in brief.members
        )
        change = " ".join(facts)
    if item.action == "listing":
        # The record does not establish when users could access the model.
        action = "公開記録"
    else:
        action = "公開" if item.action == "release" else "更新"
    facts += (
        f"{brief.provider}の記録による{action}日 {brief.day}、提供元 {item.issuer}、対象 {title}。",
    )
    if len("\n".join(facts).encode()) > 3200:
        raise Hold("INPUT_TOO_LARGE")
    event = Announcement(item.issuer, title, day, item.release, change, publisher=brief.provider)
    # This object is a provenance label, not a reusable permission to fetch or send.
    source = Source(brief.evidence_kind, brief.dataset)
    story = Story(
        brief.dataset,
        title,
        millis(earliest),
        brief.version,
        facts,
        event,
        source,
        evidence_hash(facts),
    )
    return Event(brief.event_id, (story,), routes=("durability",))


def trial(
    current: Callable[[], tuple[dict, RecordDecision, dict, datetime]],
    respond: Callable[[str, str, bytes], dict],
    *,
    observed_at: datetime,
    scheduled_at: datetime,
    banned: tuple[str, ...] = (),
):
    """Exercise one pre-identified record with injected responses. Never enqueue a draft.

    The trusted reader supplies the original acquisition, current decision, binding and
    clock. Re-evaluate on each stage and before returning anything for review.
    """

    def read():
        data, decision, binding, now = current()
        brief = prepare_brief(
            data, decision, binding, observed_at=observed_at, now=now, scheduled_at=scheduled_at
        )
        return brief, binding, now

    initial, binding, now = read()
    version = initial.version
    event = _event(initial, binding)

    def verify():
        if read()[0].version != version:
            raise Hold("EVIDENCE_CHANGED")

    def invoke(candidate, stage, **fields):
        verify()
        # daily selects product prompts for both early and daily runs.
        # The authoritative purpose is always checked by prepare_brief.
        prompt, payload = paper_pilot.inputs(
            candidate, stage, daily=True, edition=scheduled_at.astimezone(JST).date(), **fields
        )
        return respond(stage, prompt, payload)

    (row,) = paper_pilot.edit_events(
        (event,), initial.decision.grant_id, now, invoke, refill=False, banned=banned
    )
    verify()
    return dict(
        trial_only=True,
        result=row,
        record_day=initial.day,
        credit=initial.credit,
        dataset_url=initial.dataset,
        record_version=version,
    )
