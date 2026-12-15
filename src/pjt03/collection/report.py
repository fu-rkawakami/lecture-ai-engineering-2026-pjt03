"""Read-only blinded daily observation report for F01 (Dec 14-27, 2026 JST)."""

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from pjt03.adapters.dynamo import Conflict, Row, Store
from pjt03.collection.estimates import (
    MECHANICAL_RULE_ID,
    MECHANICAL_RULE_VERSION,
    Estimate,
    classify_item_mechanical,
)
from pjt03.collection.monitor import Observation
from pjt03.collection.persistence import ObservedItem, observed_items
from pjt03.common.clock import (
    EPOCH,
    JST,
    OBSERVE_START,
    OBSERVE_THROUGH,
    millis,
    observation_day,
    slot_id,
    utc,
)
from pjt03.common.config import ConfigError, Source
from pjt03.common.result import RUN_REASONS, RUN_STATUSES, known_value, safe_counts

SLOT_RE = re.compile(r"^[0-9]{8}T[0-9]{4}Z$", re.ASCII)
WEEKDAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

SUMMARY_STATUSES = frozenset(
    {"OK", "CHECK", "NOT_DUE", "NOT_YET_ACTIVE", "BLOCKED", "SOURCE_DISABLED"}
)
ISSUE_STATES = frozenset({"PUBLISHED", "EMPTY", "OFF_DAY", "GAP_SUSPECTED"})
GAP_STATUSES = frozenset({"OPEN", "RESOLVED"})
GAP_REASONS = frozenset({"GAP_SUSPECTED", "OPERATOR_CLOSED"})


def _nonnegative(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _known_optional(value: object, allowed: frozenset[str]) -> str | None:
    return value if isinstance(value, str) and value in allowed else None


def _safe_slot(value: object) -> str | None:
    return value if isinstance(value, str) and SLOT_RE.fullmatch(value) else None


@dataclass(repr=False)
class _Candidates:
    """Per publication day or whole period. Revisions share a candidate, not a material."""

    articles: dict[str, Estimate] = field(default_factory=dict)
    materials: dict[str, str] = field(default_factory=dict)

    def record(self, item: ObservedItem, estimate: Estimate) -> None:
        self.articles[item.article_id] = estimate
        if item.material_kind is not None:
            self.materials.setdefault(item.version_id, item.material_kind)

    def estimates(self) -> dict[str, int]:
        counts = Counter(self.articles.values())
        return {label: counts[label] for label in ("relevant", "likely_out", "unknown")}


def _slot_material(run: Row | None, items: list[ObservedItem]) -> Row:
    """An explicit zero is a measurement. Both counters must agree with the pages."""
    if run is None:
        return dict(mode="NOT_OBSERVED", material_saved=None, material_unavailable=None)
    saved = run.get("material_saved")
    unavailable = run.get("material_unavailable")
    refs = sum(item.material_kind is not None for item in items)
    if saved is None and unavailable is None:
        if refs:
            raise Conflict()
        return dict(mode="METADATA_ONLY", material_saved=None, material_unavailable=None)
    if _nonnegative(saved) != refs or _nonnegative(unavailable) != len(items) - refs:
        raise Conflict()
    return dict(mode="MATERIAL_REFS", material_saved=saved, material_unavailable=unavailable)


def _material_summary(versions: dict[str, str], slots: list[Row], *, period: bool) -> Row:
    """Count distinct versions separately from the number of writes at fetch time."""
    saved = [
        s["material"]["material_saved"]
        for s in slots
        if s["material"]["material_saved"] is not None
    ]
    unavailable = [
        s["material"]["material_unavailable"]
        for s in slots
        if s["material"]["material_unavailable"] is not None
    ]
    fields = dict(
        saved_by_version=len(versions),
        by_kind=dict(Counter(versions.values())),
        unavailable=sum(unavailable) if unavailable else None,
    )
    if not (versions or saved or unavailable):
        observed = (
            any(s["due_state"] == "DUE" and s["status"] == "DONE" for s in slots)
            if period
            else any(s["status"] == "DONE" for s in slots)
        )
        return dict(
            mode="METADATA_ONLY" if observed else "NOT_OBSERVED", **(fields if period else {})
        )
    if not period:
        fields["slot_saved"] = sum(saved) if saved else len(versions)
    return dict(mode="MATERIAL_REFS", **fields)


def _slot_entry(
    ts: datetime, due_state: str, run: Row | None, gap: Row | None, items: list[ObservedItem]
) -> Row:
    local = ts.astimezone(JST)
    status = known_value(run.get("status"), RUN_STATUSES, "FAILED") if run else None
    reason = known_value(run.get("reason"), RUN_REASONS, "UNEXPECTED") if run else None
    issue = _known_optional(run.get("issue_state"), ISSUE_STATES) if run else None
    gap_status = _known_optional(gap.get("status"), GAP_STATUSES) if gap else None
    gap_reason = _known_optional(gap.get("reason"), GAP_REASONS) if gap else None
    # A resolved GAP supersedes the original suspicion recorded on the RUN.
    gap_open = gap_status == "OPEN" if gap is not None else "GAP_SUSPECTED" in (reason, issue)
    confirmed = due_state == "DUE" and status == "DONE"
    if run is None:
        status = "UNSTARTED" if due_state == "DUE" else due_state
    counters = run or {}
    return {
        "slot": slot_id(ts),
        "slot_jst": local.isoformat(),
        "date": local.date().isoformat(),
        "due_state": due_state,
        "status": status,
        "reason": reason,
        "issue_state": issue,
        "attempt_no": _nonnegative(counters.get("attempt_no")) or 0,
        "resume_count": _nonnegative(counters.get("resume_count")) or 0,
        "counts": safe_counts(counters.get("counts")) or None,
        "http_304": status == "DONE" and reason == "NOT_MODIFIED",
        "gap_open": gap_open,
        "gap_status": gap_status,
        "gap_reason": gap_reason,
        "material": _slot_material(run if confirmed else None, items),
    }


def _slot_state(slot: Row) -> str:
    if slot["due_state"] != "DUE":
        return slot["due_state"]
    status = slot["status"]
    if status in (None, "UNSTARTED"):
        return "UNSTARTED"
    if status in ("READY", "WAITING", "CALLING", "STAGED"):
        return "PENDING"
    if slot["gap_open"]:
        return "GAP_OPEN"
    if status != "DONE":
        return "FAILED"
    if slot["http_304"]:
        return "NOT_MODIFIED"
    if slot["issue_state"] in ("OFF_DAY", "EMPTY"):
        return slot["issue_state"]
    return "PUBLISHED"


_DAY_PRIORITY = (
    "GAP_OPEN",
    "FAILED",
    "PENDING",
    "UNSTARTED",
    "NO_DUE",
    "NOT_ACTIVE",
    "NOT_MODIFIED",
    "EMPTY",
    "OFF_DAY",
    "PUBLISHED",
)


def _day_entry(day: date, source: Source, slots: list[Row], candidates: _Candidates) -> Row:
    statuses = {_slot_state(s) for s in slots}
    status = next((state for state in _DAY_PRIORITY if state in statuses), "NO_DUE")
    due = {s["due_state"] for s in slots}
    expected = day.weekday() in source.issue_weekdays
    only_304 = bool(slots) and all(s["http_304"] for s in slots)
    complete = bool(slots) and all(
        s["due_state"] == "DUE" and s["status"] == "DONE" and not s["gap_open"] for s in slots
    )
    # A successful 304 does not confirm a new weekday issue.
    if only_304 and source.feed_kind == "daily" and expected:
        complete = False
    count = len(candidates.articles)
    return {
        "date": day.isoformat(),
        "weekday": WEEKDAY_NAMES[day.weekday()],
        "expected_issue_day": expected,
        "due_state": "NOT_ACTIVE"
        if "NOT_ACTIVE" in due
        else "NO_DUE"
        if "NO_DUE" in due
        else "DUE",
        "status": status,
        "complete": complete,
        "gap_open": any(s["gap_open"] for s in slots),
        "http_304": only_304,
        "candidate_count": count if complete else None,
        "observed_candidates": count if complete or count else None,
        "material": _material_summary(candidates.materials, slots, period=False),
        "mechanical_estimate": candidates.estimates() if complete or count else None,
    }


def _public_summary(
    records: Observation, raw: Row, slots: list[Row], probe_wait_active: bool
) -> Row:
    state = records.state
    return {
        "status": known_value(raw.get("status"), SUMMARY_STATUSES, "CHECK"),
        "expected_slot": _safe_slot(raw.get("expected_slot")),
        "last_success_slot": _safe_slot(raw.get("last_success_slot")),
        "last_success_at": _nonnegative(raw.get("last_success_at")),
        "before_activation": raw["before_activation"],
        "due": raw["due"],
        "done": raw["done"],
        "unstarted": raw["unstarted"],
        "missed": raw["missed"],
        "pending": raw["pending"],
        "open_gaps": raw["open_gaps"],
        "not_due": sum(1 for s in slots if s["due_state"] == "NO_DUE"),
        "not_active": sum(1 for s in slots if s["due_state"] == "NOT_ACTIVE"),
        "total_slots": len(slots),
        "blocked": bool(state.get("blocked")),
        "blocked_reason": (
            known_value(state.get("blocked_reason"), RUN_REASONS, "UNEXPECTED")
            if state.get("blocked")
            else None
        ),
        "unobserved_since": _nonnegative(state.get("unobserved_since")),
        "probe_wait_active": probe_wait_active,
    }


def _totals(summary: Row, days: list[Row], slots: list[Row], candidates: _Candidates) -> Row:
    confirmed_days = sum(day["complete"] for day in days)
    complete = (
        confirmed_days == len(days)
        and summary["open_gaps"] == 0
        and summary["before_activation"] == 0
        and summary["due"] == summary["done"] == len(slots)
        and summary["last_success_slot"] == summary["expected_slot"]
        and not summary["blocked"]
        and summary["unobserved_since"] is None
    )
    count = len(candidates.articles)
    return {
        "window": {
            "start_jst": OBSERVE_START.date().isoformat(),
            "end_jst": OBSERVE_THROUGH.date().isoformat(),
            "day_count": len(days),
            "cutoff_rule": "JST previous 18:00 excl to 18:00 incl",
        },
        "complete": complete,
        "confirmed_days": confirmed_days,
        "incomplete_or_unobserved_days": len(days) - confirmed_days,
        "day_status_counts": dict(Counter(day["status"] for day in days)),
        "confirmed_14d_distinct_candidates": count if complete else None,
        "observed_distinct_candidates": count if summary["done"] else None,
        "material": _material_summary(candidates.materials, slots, period=True),
        "mechanical_estimate": {
            "is_f02": False,
            "f02_status": "NOT_F02",
            "rule_id": MECHANICAL_RULE_ID,
            "rule_version": MECHANICAL_RULE_VERSION,
            "scope": "all_14_days" if complete else "confirmed_observed_only",
            "complete": complete,
            "counts": candidates.estimates() if summary["done"] else None,
        },
    }


def build_observation_report(
    store: Store,
    source: Source,
    activated_at: datetime,
    now: datetime,
    *,
    probe_wait: int | None = None,
) -> dict[str, Any]:
    """Generate a blinded read-only observation report for Dec 14-27, 2026 JST."""
    if store.settings.purpose != "observe" or store.settings.fetch_enabled:
        raise ConfigError("PURPOSE_DENIED")
    now, active_since = utc(now), utc(activated_at)
    records = Observation.read(store, source)
    raw = records.summary(active_since, now)
    first = OBSERVE_START.date()
    days = [first + timedelta(days=i) for i in range((OBSERVE_THROUGH.date() - first).days + 1)]
    by_day = {day: _Candidates() for day in days}
    period = _Candidates()
    slots: list[Row] = []
    by_slot_day: dict[date, list[Row]] = {day: [] for day in days}

    for ts in records.slots:
        key = slot_id(ts)
        run = records.runs.get(key)
        due = "NOT_ACTIVE" if ts < active_since else "NO_DUE" if ts > now else "DUE"
        items = []
        if due == "DUE" and run is not None and run.get("status") == "DONE":
            items = observed_items(store, source.source_id, key, run)
        entry = _slot_entry(ts, due, run, records.gaps.get(key), items)
        slots.append(entry)
        slot_day = ts.astimezone(JST).date()
        if slot_day in by_slot_day:
            by_slot_day[slot_day].append(entry)
        # Publication cutoff and collection slot date are distinct.
        for item in items:
            pub_day = observation_day(EPOCH + timedelta(milliseconds=item.published_at))
            estimate = classify_item_mechanical(item.title, item.categories, item.announce_type)
            if pub_day in by_day:
                by_day[pub_day].record(item, estimate)
            period.record(item, estimate)

    summary = _public_summary(
        records, raw, slots, probe_wait is not None and millis(now) < probe_wait
    )
    daily = [_day_entry(day, source, by_slot_day[day], by_day[day]) for day in days]
    return {
        "report_type": "observation_daily_blinded",
        "purpose": "observe",
        "generated_at_jst": now.astimezone(JST).isoformat(),
        "blinded": True,
        "summary": summary,
        "totals": _totals(summary, daily, slots, period),
        "days": daily,
        "slots": slots,
    }
