"""Persist and sanitize per-source discovery outcomes for the admin dashboard."""

import re
from datetime import date

from pjt03.common.config import digest

from .route_outcomes import _REASONS as _ROUTE_REASONS
from .route_outcomes import recorded_outcome

_STATUSES = frozenset(
    {"DONE", "EMPTY", "PARTIAL", "HELD", "FAILED", "PENDING", "NOT_RUN", "UNRECORDED"}
)
_NO_COUNT = frozenset({"HELD", "FAILED", "PENDING", "NOT_RUN", "UNRECORDED"})
_NO_REACHED = frozenset({"NOT_RUN", "UNRECORDED"})
_REASONS = _ROUTE_REASONS | {
    "UNCONFIRMED",
    "AUTO_LIMIT",
    "HISTORY_UNAVAILABLE",
    "STALE_ISSUE",
    "INVALID_FEED",
}
_FIXED = {
    "arxiv": ("arXiv", "PAPER"),
    "durability": ("Durability Curve", "MODEL"),
    "hf_hub": ("Hugging Face Hub", "MODEL"),
    "web_search.ja": ("Web検索（日本語）", "SEARCH_RESULT"),
    "web_search.en": ("Web検索（英語）", "SEARCH_RESULT"),
    "cloud_notes": ("Google Cloud Gemini専用", "UPDATE"),
    "bulletin.gcp": ("Google Cloud（全製品）", "UPDATE"),
    "bulletin.workers": ("Cloudflare Workers AI", "UPDATE"),
    "bulletin.gateway": ("Cloudflare AI Gateway", "UPDATE"),
    "bulletin.kubernetes": ("Kubernetes ブログ", "UPDATE"),
}
_FIXED_ORDER = {sid: index for index, sid in enumerate(_FIXED)}
_FEED_PREFIXES = {"official_rss": "公式RSS", "report_rss": "報道RSS"}
_FEED_ID_RE = re.compile(r"(official_rss|report_rss)\.([0-9a-f]{16})")


def _non_neg_int(value):
    return value if type(value) is int and value >= 0 else None


def _meta(source_id):
    if type(source_id) is not str:
        return None
    if source_id in _FIXED:
        return _FIXED[source_id]
    if match := _FEED_ID_RE.fullmatch(source_id):
        route, suffix = match.groups()
        return f"{_FEED_PREFIXES[route]}（{suffix[:8]}）", "UPDATE"
    return None


def _order_key(source_id):
    if source_id in _FIXED_ORDER:
        return (0, _FIXED_ORDER[source_id], source_id)
    return (1 if source_id.startswith("official_rss.") else 2, 0, source_id)


def _entry(status, count=None, reason=None, dated_count=None):
    return dict(status=status, count=count, reason=reason, dated_count=dated_count)


def _from_route(row, *, allow_dated=False):
    if not isinstance(row, dict) or row.get("status") == "UNRECORDED":
        return _entry("UNRECORDED")
    summary = recorded_outcome(row)
    if summary["status"] == "HELD" and summary["reason"] in (
        "INTERVAL",
        "ROUTE_BLOCKED",
        "RESERVATION_CONFLICT",
    ):
        return _entry("NOT_RUN", reason=summary["reason"])
    count = summary["count"]
    dated = _non_neg_int(row.get("dated_count")) if allow_dated and isinstance(row, dict) else None
    if (
        not allow_dated
        or summary["status"] not in ("DONE", "EMPTY", "PARTIAL")
        or type(count) is not int
        or dated is None
        or dated > count
    ):
        dated = None
    return _entry(summary["status"], count, summary["reason"] or None, dated)


def _attempt_entry(attempt):
    if not isinstance(attempt, dict):
        return _entry("UNRECORDED")
    state = attempt.get("state")
    if state == "DONE":
        count = _non_neg_int(attempt.get("obtained"))
        if count is not None:
            return _entry("DONE" if count else "EMPTY", count, dated_count=count)
        return _entry("UNRECORDED")
    if state in ("AUTO_LIMIT", "HISTORY_UNAVAILABLE"):
        return _entry("NOT_RUN", reason=state)
    if state == "FAILED":
        return _entry("FAILED")
    if state in ("STARTED", "OUTCOME_UNKNOWN"):
        return _entry("UNRECORDED", reason="OUTCOME_UNKNOWN")
    return _entry("UNRECORDED")


def valid_ids(value):
    """Return a copy of a non-empty list of unique allowlisted source IDs, or None."""
    if (
        type(value) is not list
        or not value
        or any(type(sid) is not str or _meta(sid) is None for sid in value)
        or len(set(value)) != len(value)
    ):
        return None
    return list(value)


def feed_id(route, endpoint):
    """Hash the feed endpoint so renewing its grant does not change the source ID."""
    if (
        type(route) is not str
        or route not in _FEED_PREFIXES
        or type(endpoint) is not str
        or not endpoint
    ):
        raise ValueError("invalid feed id")
    return f"{route}.{digest(endpoint.encode())[:16]}"


def papers(count, failure="", held=0):
    """Distinct arrivals before the age filter. A failed fetch never measures zero."""
    if failure or held:
        reason = failure if isinstance(failure, str) and failure in _REASONS else None
        if not failure and not count:
            return _entry("HELD")
        return _entry("PARTIAL" if count else "FAILED", count or None, reason)
    return _entry("DONE" if count else "EMPTY", count)


def capture(run, board, binding, *, papers_pending=False):
    """Write run['source_outcomes'] after route_outcomes.capture validated board."""
    day = date.fromisoformat(run["sk"])
    planned = binding["discovery_plan"]["routes"]
    routes = board.get("view", {}).get("routes", [])
    index = {r["id"]: r for r in routes if isinstance(r, dict) and isinstance(r.get("id"), str)}
    outcomes = {"arxiv": _from_route(index.get("arxiv"))}
    if papers_pending or board.get("pending_empty"):
        outcomes["arxiv"] = _entry("PENDING")
    elif board.get("paper_failure"):
        outcomes["arxiv"] = papers(0, board["paper_failure"])
    elif (total := _non_neg_int(board.get("papers_obtained"))) is not None:
        outcomes["arxiv"] = papers(total, board.get("papers_failed"), board.get("papers_held"))
    for route in ("durability", "hf_hub"):
        if route in planned:
            outcomes[route] = _from_route(index.get(route), allow_dated=route == "durability")
    if "web_search" in planned:
        from pjt03.discovery.runs import REQUESTS

        results = board.get("search_results")
        results = results if isinstance(results, dict) else {}
        for lang in REQUESTS["web_search"]:
            row = results.get(lang)
            outcomes[f"web_search.{lang}"] = (
                _from_route(row) if isinstance(row, dict) else _entry("UNRECORDED")
            )
    if binding.get("purpose") == "early":
        from pjt03.operations import (
            bulletin_updates,
            cloud_updates,
            direct_feed,
            feed_rules,
            media_feed,
        )

        if cloud_updates.scope(binding, day):
            matched = _non_neg_int(run.get("cloud_obtained"))
            if run.get("cloud_not_run"):
                outcomes["cloud_notes"] = _entry("NOT_RUN", reason="INTERVAL")
            elif matched is not None:
                status = "PARTIAL" if run.get("cloud_held") else ("DONE" if matched else "EMPTY")
                outcomes["cloud_notes"] = _entry(status, matched, dated_count=matched)
            elif run.get("cloud_failure") is True:
                outcomes["cloud_notes"] = _entry("FAILED")
            else:
                outcomes["cloud_notes"] = _entry("UNRECORDED")
        bcounts = run.get("bulletin_counts")
        bcounts = bcounts if isinstance(bcounts, dict) else {}
        for name in bulletin_updates.scopes(binding, day):
            sid = f"bulletin.{name}"
            if sid not in _FIXED:
                continue
            raw_count = bcounts.get(name)
            if name in run.get("bulletin_not_run", ()):
                outcomes[sid] = _entry("NOT_RUN", reason="INTERVAL")
            elif type(raw_count) is int and raw_count == -1:
                outcomes[sid] = _entry("FAILED")
            elif (count := _non_neg_int(raw_count)) is not None:
                outcomes[sid] = _entry("DONE" if count else "EMPTY", count, dated_count=count)
            else:
                outcomes[sid] = _entry("UNRECORDED")
        if binding.get("feed_rules"):
            single = board.get("feed_attempt")
            media = board.get("media_attempts")
            media = media if isinstance(media, dict) else {}
            for key, rule in feed_rules.discovery_scopes(binding, day):
                is_media = media_feed.opted_in(rule)
                sid = feed_id(media_feed.ROUTE if is_media else direct_feed.ROUTE, rule["feed"])
                attempt = media.get(key) if is_media else single
                matched_attempt = (
                    attempt if isinstance(attempt, dict) and attempt.get("rule") == key else None
                )
                outcomes[sid] = _attempt_entry(matched_attempt)
    run["source_outcomes"] = outcomes


def _sanitize_row(sid, row, raw_reached, has_reached):
    display_name, unit = _meta(sid)
    row = row if isinstance(row, dict) else {}
    raw_status = row.get("status")
    status = raw_status if type(raw_status) is str and raw_status in _STATUSES else "UNRECORDED"
    demoted = status != raw_status
    count = _non_neg_int(row.get("count"))
    if (status == "DONE" and (count is None or count == 0)) or (status == "EMPTY" and count != 0):
        status, count, demoted = "UNRECORDED", None, True
    elif status in _NO_COUNT:
        count = None
    dated = (
        _non_neg_int(row.get("dated_count")) if sid == "durability" or unit == "UPDATE" else None
    )
    if dated is not None and (count is None or dated > count):
        dated = None
    raw_reason = row.get("reason")
    if status in ("DONE", "EMPTY") or demoted:
        reason = None
    elif type(raw_reason) is str and raw_reason in _REASONS:
        reason = raw_reason
    else:
        reason = None
    if status in _NO_REACHED or not has_reached:
        reached = None
    elif sid not in raw_reached:
        reached = 0
    else:
        reached = _non_neg_int(raw_reached[sid])
    return dict(
        source_id=sid,
        display_name=display_name,
        status=status,
        count=count,
        unit=unit,
        reached=reached,
        dated_count=dated,
        reason_code=reason,
    )


def display(run):
    """Reconstruct safe admin output for Day.source_outcomes."""
    if not isinstance(run, dict) or "source_outcomes" not in run:
        return None
    raw = run["source_outcomes"]
    if not isinstance(raw, dict):
        return None
    if not raw:
        return []
    raw_reached = run.get("source_reached")
    has_reached = isinstance(raw_reached, dict)
    return [
        _sanitize_row(sid, raw[sid], raw_reached, has_reached)
        for sid in sorted((k for k in raw if _meta(k) is not None), key=_order_key)
    ] or None
