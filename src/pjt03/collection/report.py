"""Read-only blinded daily observation report for F01 (Dec 14-27, 2026 JST)."""

import re
import unicodedata
from datetime import date, datetime, timedelta
from typing import Any, Literal

from pjt03.adapters.dynamo import Conflict, Row, Store
from pjt03.collection.feed import in_window, validate_material_ref, version_id
from pjt03.collection.monitor import check_observation, observation_slots
from pjt03.collection.persistence import _read_parts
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
from pjt03.common.config import ConfigError, Source, digest

MECHANICAL_RULE_ID = "cs-cl-title-category-heuristic"
MECHANICAL_RULE_VERSION = "v1"

SLOT_RE = re.compile(r"^[0-9]{8}T[0-9]{4}Z$", re.ASCII)
WEEKDAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

SUMMARY_STATUSES = frozenset(
    {"OK", "CHECK", "NOT_DUE", "NOT_YET_ACTIVE", "BLOCKED", "SOURCE_DISABLED"}
)
RUN_STATUSES = frozenset(
    {
        "DONE",
        "INCOMPLETE",
        "SKIPPED",
        "FAILED",
        "MISSED",
        "BLOCKED",
        "READY",
        "WAITING",
        "CALLING",
        "STAGED",
    }
)
RUN_REASONS = frozenset(
    {
        "OK",
        "ALREADY_DONE",
        "NOT_MODIFIED",
        "GAP_SUSPECTED",
        "NO_DUE_SLOT",
        "SOURCE_DISABLED",
        "TOO_EARLY",
        "INVALID_EVENT",
        "CONFIG_INVALID",
        "PURPOSE_DENIED",
        "STORE_CONFLICT",
        "LEASE_LOST",
        "LEASE_BUSY",
        "REVISION_MISMATCH",
        "WINDOW_CLOSED",
        "TIME_SLICE",
        "RETRY_LIMIT",
        "FETCH_REFUSED",
        "TEMPORARY_FAILURE",
        "FETCH_CONFIG_ERROR",
        "OUTCOME_UNKNOWN",
        "RETRY_AFTER_REVIEW",
        "INVALID_FEED",
        "OPERATOR_CLOSED",
        "NON_PUBLIC",
        "UNEXPECTED",
    }
)
ISSUE_STATES = frozenset({"PUBLISHED", "EMPTY", "OFF_DAY", "GAP_SUSPECTED"})
GAP_STATUSES = frozenset({"OPEN", "RESOLVED"})
GAP_REASONS = frozenset({"GAP_SUSPECTED", "OPERATOR_CLOSED"})
COUNT_KEYS = ("received", "outside", "held", "duplicate", "created", "updated", "known")

_RELEVANT_TITLE_RE = re.compile(
    r"\b("
    r"language models?|llms?|large language|transformers?|attention|rag|"
    r"retrieval[- ]augmented|agents?|agentic|prompt(?:ing|s)?|"
    r"fine[- ]tun(?:e|ed|ing)|alignment|rlhf|dpo|preference optimization|"
    r"benchmarks?|evaluat(?:e|ed|ing|ion)|reasoning|multimodal|"
    r"code generation|coding|tool use|function calling|instruction|"
    r"hallucinations?|safety|jailbreaks?|guardrails?|"
    r"quantiz(?:e|ed|ing|ation)|distill(?:ed|ing|ation)|inference|"
    r"tokeniz(?:e|er|ing|ation)|embeddings?|semantic search|"
    r"summariz(?:e|ing|ation)|translation|question answering|dialog(?:ue)?|"
    r"chatbots?|named entity|sentiment|natural language|nlp|"
    r"synthetic data|structured output"
    r")\b"
)
_LIKELY_OUT_TITLE_RE = re.compile(
    r"\b("
    r"erratum|corrigendum|retraction|preface|proceedings|"
    r"workshop summary|shared task overview|"
    r"phonolog(?:y|ical)|morpholog(?:y|ical)|etymolog(?:y|ical)|"
    r"historical linguistics|ancient|sanskrit|latin|cuneiform|hieroglyph|"
    r"dialects?|dialectal|prosod(?:y|ic)|acoustic model|audiometric|"
    r"eeg|fmri|clinical trial|radiology|pathology"
    r")\b"
)
_OUT_ADJACENT_CATS = frozenset(
    {"q-bio.NC", "q-bio.QM", "q-bio.BM", "physics.soc-ph", "eess.SP", "math.LO"}
)


def _known(value: object, allowed: frozenset[str], fallback: str) -> str:
    return value if isinstance(value, str) and value in allowed else fallback


def _known_optional(value: object, allowed: frozenset[str]) -> str | None:
    return value if isinstance(value, str) and value in allowed else None


def _safe_slot(value: object) -> str | None:
    return value if isinstance(value, str) and SLOT_RE.fullmatch(value) else None


def _safe_counts(raw: object) -> dict[str, int] | None:
    if not isinstance(raw, dict):
        return None
    out = {
        key: raw[key]
        for key in COUNT_KEYS
        if key in raw and type(raw[key]) is int and raw[key] >= 0
    }
    return out if out else None


def _optional_nonneg_int(row: Row, *keys: str) -> int | None:
    for key in keys:
        if key in row and row[key] is not None:
            val = row[key]
            if type(val) is int and val >= 0:
                return val
            raise Conflict()
    return None


def classify_item_mechanical(
    title: object,
    categories: object,
    announce_type: object = None,
) -> Literal["relevant", "likely_out", "unknown"]:
    """Deterministic title/category heuristic. Strictly mechanical and NOT F02."""
    if (
        not isinstance(title, str)
        or not title.strip()
        or not isinstance(categories, list)
        or not categories
    ):
        return "unknown"
    norm_title = unicodedata.normalize("NFC", title).casefold()
    cats = {unicodedata.normalize("NFC", c) for c in categories if isinstance(c, str) and c.strip()}
    if not cats:
        return "unknown"
    rel_hit = bool(_RELEVANT_TITLE_RE.search(norm_title))
    out_hit = bool(_LIKELY_OUT_TITLE_RE.search(norm_title))
    if rel_hit and not out_hit:
        return "relevant"
    if out_hit and not rel_hit:
        return "likely_out"
    if rel_hit and out_hit:
        return "unknown"
    if "cs.CL" not in cats or (announce_type == "cross" and bool(cats & _OUT_ADJACENT_CATS)):
        return "likely_out"
    return "unknown"


def _read_confirmed_slot_items(
    store: Store, source_id: str, slot_key: str, run: Row, *, private_rows=None
) -> list[dict[str, Any]]:
    """Read and verify completed PART items for one confirmed DONE RUN only."""
    if run.get("status") != "DONE":
        return []
    if run.get("reason") == "NOT_MODIFIED":
        return []
    number = run.get("staged_attempt")
    if type(number) is not int or number < 1:
        raise Conflict()
    job_pk = f"JOB#{source_id}#{slot_key}"
    attempt = store.get(job_pk, f"TRY#{number}")
    if (
        not attempt
        or attempt.get("status") != "SETTLED"
        or attempt.get("manifest_hash") != run.get("manifest_hash")
        or attempt.get("part_count") != run.get("part_count")
    ):
        raise Conflict()
    parts = _read_parts(store, job_pk, attempt)
    if parts is None:
        raise Conflict()
    raw_items = [item for part in parts for item in part["items"]]
    if type(run.get("next_item")) is not int or len(raw_items) != run["next_item"]:
        raise Conflict()

    projected: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            raise Conflict()
        try:
            canonical_url = item["canonical_url"]
            aid = item["article_id"]
            vid = item["version_id"]
            title = item["title"]
            published_at = item["published_at"]
            categories = item["categories"]
        except KeyError:
            raise Conflict() from None
        if (
            not isinstance(canonical_url, str)
            or not isinstance(aid, str)
            or not isinstance(vid, str)
            or not isinstance(title, str)
            or type(published_at) is not int
            or not isinstance(categories, list)
        ):
            raise Conflict()
        expected_aid = digest(canonical_url.encode())
        expected_vid = version_id(
            expected_aid,
            title,
            published_at,
            categories,
            item.get("source_version"),
        )
        if expected_aid != aid or expected_vid != vid:
            raise Conflict()
        if not in_window("observe", published_at):
            raise ConfigError("PURPOSE_DENIED")
        pub_day = observation_day(EPOCH + timedelta(milliseconds=published_at))
        material_kind: str | None = None
        if "material" in item and item["material"] is not None:
            try:
                material_kind = validate_material_ref(item["material"])["kind"]
            except ValueError:
                raise Conflict() from None
        if private_rows is not None:
            private_rows.append(
                dict(
                    canonical_url=canonical_url,
                    title=title,
                    categories=categories,
                    published_at=published_at,
                    version_id=vid,
                    announce_type=item.get("announce_type"),
                    fetched_at=run["fetched_at"],
                )
            )
        projected.append(
            {
                "article_id": aid,
                "version_id": vid,
                "pub_day": pub_day,
                "material_kind": material_kind,
                "estimate": classify_item_mechanical(title, categories, item.get("announce_type")),
            }
        )
    return projected


def _day_material_summary(
    versions: dict[str, str],
    slot_entries: list[dict[str, Any]],
) -> dict[str, Any]:
    by_kind: dict[str, int] = {}
    for kind in versions.values():
        by_kind[kind] = by_kind.get(kind, 0) + 1
    run_saved = [
        s["material"]["material_saved"]
        for s in slot_entries
        if s["material"]["material_saved"] is not None
    ]
    run_unavail = [
        s["material"]["material_unavailable"]
        for s in slot_entries
        if s["material"]["material_unavailable"] is not None
    ]
    has_refs_or_counts = bool(versions or run_saved or run_unavail)
    if not has_refs_or_counts:
        return {
            "mode": "METADATA_ONLY"
            if any(s["status"] == "DONE" for s in slot_entries)
            else "NOT_OBSERVED"
        }
    return {
        "mode": "MATERIAL_REFS",
        "saved_by_version": len(versions),
        "by_kind": by_kind,
        "slot_saved": sum(run_saved) if run_saved else len(versions),
        "unavailable": sum(run_unavail) if run_unavail else None,
    }


def _slot_status_for_day(slot_entries: list[dict[str, Any]]) -> str:
    statuses = [s["day_slot_state"] for s in slot_entries]
    for candidate in (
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
    ):
        if candidate in statuses:
            return candidate
    return "UNSTARTED"


def _classify_slot_state(
    due_state: str,
    run_status: str | None,
    run_reason: str | None,
    issue_state: str | None,
    gap_open: bool,
) -> str:
    if due_state == "NOT_ACTIVE":
        return "NOT_ACTIVE"
    if due_state == "NO_DUE":
        return "NO_DUE"
    if run_status is None:
        return "UNSTARTED"
    if run_status in ("READY", "WAITING", "CALLING", "STAGED"):
        return "PENDING"
    if gap_open:
        return "GAP_OPEN"
    if run_status != "DONE":
        return "FAILED"
    if run_reason == "NOT_MODIFIED":
        return "NOT_MODIFIED"
    if issue_state == "OFF_DAY":
        return "OFF_DAY"
    if issue_state == "EMPTY":
        return "EMPTY"
    return "PUBLISHED"


def _tally_estimates(
    articles: dict[str, Literal["relevant", "likely_out", "unknown"]],
) -> dict[str, int]:
    counts = {"relevant": 0, "likely_out": 0, "unknown": 0}
    for label in articles.values():
        counts[label] += 1
    return counts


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

    now_utc = utc(now)
    now_ms = millis(now_utc)
    active_since = utc(activated_at)

    raw_summary = check_observation(store, source, active_since, now_utc)
    pk = f"SRC#{source.source_id}"
    state = store.get(pk, "STATE")
    runs_by_slot = {row["sk"].removeprefix("RUN#"): row for row in store.query(pk, "RUN#")}
    gaps_by_slot = {row["sk"].removeprefix("GAP#"): row for row in store.query(pk, "GAP#")}

    all_slots = observation_slots(source)
    all_slot_keys = {slot_id(ts) for ts in all_slots}
    extra_open_gaps = sum(
        1
        for key, row in gaps_by_slot.items()
        if key not in all_slot_keys and row.get("status") == "OPEN"
    )

    first_day = OBSERVE_START.date()
    last_day = OBSERVE_THROUGH.date()
    observe_days = [first_day + timedelta(days=i) for i in range((last_day - first_day).days + 1)]

    # Per-day and overall deduplicated maps (never storing titles, URLs, or IDs in output).
    day_articles: dict[date, dict[str, Literal["relevant", "likely_out", "unknown"]]] = {
        d: {} for d in observe_days
    }
    day_materials: dict[date, dict[str, str]] = {d: {} for d in observe_days}
    all_articles: dict[str, Literal["relevant", "likely_out", "unknown"]] = {}
    all_materials: dict[str, str] = {}
    slots_by_day: dict[date, list[dict[str, Any]]] = {d: [] for d in observe_days}
    slot_entries: list[dict[str, Any]] = []
    confirmed_done_slots = 0

    for ts in all_slots:
        key = slot_id(ts)
        ts_jst = ts.astimezone(JST)
        slot_day = ts_jst.date()

        if ts < active_since:
            due_state = "NOT_ACTIVE"
        elif ts > now_utc:
            due_state = "NO_DUE"
        else:
            due_state = "DUE"

        run = runs_by_slot.get(key)
        gap = gaps_by_slot.get(key)

        run_status = _known(run.get("status"), RUN_STATUSES, "FAILED") if run else None
        run_reason = _known(run.get("reason"), RUN_REASONS, "UNEXPECTED") if run else None
        issue_state = _known_optional(run.get("issue_state"), ISSUE_STATES) if run else None
        gap_status = _known_optional(gap.get("status"), GAP_STATUSES) if gap else None
        gap_reason = _known_optional(gap.get("reason"), GAP_REASONS) if gap else None
        if gap is not None:
            gap_open = gap_status == "OPEN"
        else:
            gap_open = bool(
                run is not None
                and (run_reason == "GAP_SUSPECTED" or issue_state == "GAP_SUSPECTED")
            )

        slot_items: list[dict[str, Any]] = []
        if due_state == "DUE" and run is not None and run.get("status") == "DONE":
            confirmed_done_slots += 1
            slot_items = _read_confirmed_slot_items(store, source.source_id, key, run)
            for proj in slot_items:
                pub_day = proj["pub_day"]
                aid = proj["article_id"]
                vid = proj["version_id"]
                est = proj["estimate"]
                if pub_day in day_articles:
                    day_articles[pub_day][aid] = est
                all_articles[aid] = est
                mat_kind = proj["material_kind"]
                if mat_kind is not None:
                    if pub_day in day_materials:
                        day_materials[pub_day].setdefault(vid, mat_kind)
                    all_materials.setdefault(vid, mat_kind)

        # These are observed results, never an inference from A04's general text flags.
        saved = unavailable = None
        confirmed = due_state == "DUE" and run_status == "DONE"
        if confirmed:
            saved = _optional_nonneg_int(run, "material_saved")
            unavailable = _optional_nonneg_int(run, "material_unavailable")
            references = sum(proj["material_kind"] is not None for proj in slot_items)
            if saved is not None or unavailable is not None:
                if saved != references or unavailable != len(slot_items) - references:
                    raise Conflict()
            elif references:
                raise Conflict()
        slot_material = {
            "mode": (
                "MATERIAL_REFS"
                if saved is not None
                else "METADATA_ONLY"
                if confirmed
                else "NOT_OBSERVED"
            ),
            "material_saved": saved,
            "material_unavailable": unavailable,
        }

        attempt_no = run.get("attempt_no", 0) if run else 0
        resume_count = run.get("resume_count", 0) if run else 0
        if type(attempt_no) is not int or attempt_no < 0:
            attempt_no = 0
        if type(resume_count) is not int or resume_count < 0:
            resume_count = 0

        day_slot_state = _classify_slot_state(
            due_state, run_status, run_reason, issue_state, gap_open
        )
        slot_status = (
            run_status if run is not None else (due_state if due_state != "DUE" else "UNSTARTED")
        )
        entry = {
            "slot": key,
            "slot_jst": ts_jst.isoformat(),
            "date": slot_day.isoformat(),
            "due_state": due_state,
            "status": slot_status,
            "reason": run_reason,
            "issue_state": issue_state,
            "attempt_no": attempt_no,
            "resume_count": resume_count,
            "counts": _safe_counts(run.get("counts")) if run else None,
            "http_304": bool(run_status == "DONE" and run_reason == "NOT_MODIFIED"),
            "gap_open": gap_open,
            "gap_status": gap_status,
            "gap_reason": gap_reason,
            "material": slot_material,
            "day_slot_state": day_slot_state,
        }
        slot_entries.append(entry)
        if slot_day in slots_by_day:
            slots_by_day[slot_day].append(entry)

    days_out: list[dict[str, Any]] = []
    day_status_counts: dict[str, int] = {}
    for d in observe_days:
        day_slots = slots_by_day[d]
        articles = day_articles[d]
        status = _slot_status_for_day(day_slots) if day_slots else "NO_DUE"
        day_status_counts[status] = day_status_counts.get(status, 0) + 1
        gap_open = any(s["gap_open"] for s in day_slots)
        http_304 = bool(day_slots) and all(s["http_304"] for s in day_slots)
        due_state = (
            "NOT_ACTIVE"
            if any(s["due_state"] == "NOT_ACTIVE" for s in day_slots)
            else ("NO_DUE" if any(s["due_state"] == "NO_DUE" for s in day_slots) else "DUE")
        )
        complete = bool(day_slots) and all(
            s["due_state"] == "DUE" and s["status"] == "DONE" and not s["gap_open"]
            for s in day_slots
        )
        # A 304 can confirm a successful request but cannot establish a new weekday issue.
        if http_304 and source.feed_kind == "daily" and d.weekday() in source.issue_weekdays:
            complete = False
        observed_count = len(articles) if (complete or articles) else None
        candidate_count = len(articles) if complete else None
        estimate = _tally_estimates(articles) if observed_count is not None else None
        days_out.append(
            {
                "date": d.isoformat(),
                "weekday": WEEKDAY_NAMES[d.weekday()],
                "expected_issue_day": d.weekday() in source.issue_weekdays,
                "due_state": due_state,
                "status": status,
                "complete": complete,
                "gap_open": gap_open,
                "http_304": http_304,
                "candidate_count": candidate_count,
                "observed_candidates": observed_count,
                "material": _day_material_summary(day_materials[d], day_slots),
                "mechanical_estimate": estimate,
            }
        )

    # Strip day_slot_state helper from public slot rows.
    public_slots = [{k: v for k, v in row.items() if k != "day_slot_state"} for row in slot_entries]

    unobserved_since = state.get("unobserved_since")
    unobserved_since_val = (
        unobserved_since if type(unobserved_since) is int and unobserved_since >= 0 else None
    )
    last_success_at = raw_summary.get("last_success_at")
    last_success_at_val = (
        last_success_at if type(last_success_at) is int and last_success_at >= 0 else None
    )

    summary = {
        "status": _known(raw_summary.get("status"), SUMMARY_STATUSES, "CHECK"),
        "expected_slot": _safe_slot(raw_summary.get("expected_slot")),
        "last_success_slot": _safe_slot(raw_summary.get("last_success_slot")),
        "last_success_at": last_success_at_val,
        "before_activation": raw_summary["before_activation"],
        "due": raw_summary["due"],
        "done": raw_summary["done"],
        "unstarted": raw_summary["unstarted"],
        "missed": raw_summary["missed"],
        "pending": raw_summary["pending"],
        "open_gaps": raw_summary["open_gaps"],
        "not_due": sum(1 for s in slot_entries if s["due_state"] == "NO_DUE"),
        "not_active": sum(1 for s in slot_entries if s["due_state"] == "NOT_ACTIVE"),
        "total_slots": len(all_slots),
        "blocked": bool(state.get("blocked")),
        "blocked_reason": (
            _known(state.get("blocked_reason"), RUN_REASONS, "UNEXPECTED")
            if state.get("blocked")
            else None
        ),
        "unobserved_since": unobserved_since_val,
        "probe_wait_active": bool(probe_wait is not None and now_ms < probe_wait),
    }

    all_complete = (
        bool(days_out)
        and all(day["complete"] for day in days_out)
        and summary["open_gaps"] == 0
        and extra_open_gaps == 0
        and summary["before_activation"] == 0
        and summary["due"] == len(all_slots)
        and summary["done"] == len(all_slots)
        and summary["last_success_slot"] == summary["expected_slot"]
        and not summary["blocked"]
        and unobserved_since_val is None
    )

    all_by_kind: dict[str, int] = {}
    for kind in all_materials.values():
        all_by_kind[kind] = all_by_kind.get(kind, 0) + 1
    slot_unavail_vals = [
        s["material"]["material_unavailable"]
        for s in public_slots
        if s["material"]["material_unavailable"] is not None
    ]
    slot_saved_vals = [
        s["material"]["material_saved"]
        for s in public_slots
        if s["material"]["material_saved"] is not None
    ]
    if not all_materials and not slot_saved_vals and not slot_unavail_vals:
        total_material: dict[str, Any] = {
            "mode": "METADATA_ONLY" if confirmed_done_slots else "NOT_OBSERVED",
            "saved_by_version": 0,
            "by_kind": {},
            "unavailable": None,
        }
    else:
        total_material = {
            "mode": "MATERIAL_REFS",
            "saved_by_version": len(all_materials),
            "by_kind": all_by_kind,
            "unavailable": sum(slot_unavail_vals) if slot_unavail_vals else None,
        }

    confirmed_days = sum(1 for day in days_out if day["complete"])
    totals = {
        "window": {
            "start_jst": first_day.isoformat(),
            "end_jst": last_day.isoformat(),
            "day_count": len(observe_days),
            "cutoff_rule": "JST previous 18:00 excl to 18:00 incl",
        },
        "complete": all_complete,
        "confirmed_days": confirmed_days,
        "incomplete_or_unobserved_days": len(observe_days) - confirmed_days,
        "day_status_counts": day_status_counts,
        "confirmed_14d_distinct_candidates": len(all_articles) if all_complete else None,
        "observed_distinct_candidates": len(all_articles) if confirmed_done_slots else None,
        "material": total_material,
        "mechanical_estimate": {
            "is_f02": False,
            "f02_status": "NOT_F02",
            "rule_id": MECHANICAL_RULE_ID,
            "rule_version": MECHANICAL_RULE_VERSION,
            "scope": "all_14_days" if all_complete else "confirmed_observed_only",
            "complete": all_complete,
            "counts": _tally_estimates(all_articles) if confirmed_done_slots else None,
        },
    }

    return {
        "report_type": "observation_daily_blinded",
        "purpose": "observe",
        "generated_at_jst": now_utc.astimezone(JST).isoformat(),
        "blinded": True,
        "summary": summary,
        "totals": totals,
        "days": days_out,
        "slots": public_slots,
    }
