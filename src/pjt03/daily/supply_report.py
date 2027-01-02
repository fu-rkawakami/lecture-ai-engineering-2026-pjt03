"""Offline supply-diversity and initial-supply report over existing ledger records.

Pure aggregation only: no AWS access, no network calls, no mutation of saved rows,
and no raw text, identifiers, URLs, grants, or file paths in outputs or errors.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import date, timedelta

from pjt03.discovery.briefs import CHART
from pjt03.discovery.bulletins import GCP
from pjt03.discovery.cloud_notes import PAGE as CLOUD_PAGE
from pjt03.discovery.publishers import (
    ANNOUNCEMENTS,
    ORGANIZATIONS,
    RESEARCH_POSTS,
    publication_key,
    recognized_issuer,
)
from pjt03.editorial.selection import LECTURES, TOPICS
from pjt03.operations.release_identity import announcement_key

from . import pipeline, supply
from .publication import named, published_day, read_issue
from .route_outcomes import _RECORD_OUTCOMES

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_FEED_ROUTE_RE = re.compile(r"^(official_rss|report_rss)\.[0-9a-f]{16}$")

_MODES = frozenset({"daily", "early"})
_RUN_STATES_UNRUN = frozenset(
    {"FAILED", "WAITING", "RUNNING", "DISABLED", "EXPIRED", "NOT_CONFIGURED", "IDLE", "CONFLICT"}
)
_FIXED_ROUTES = frozenset(
    {
        "arxiv",
        "durability",
        "hf_hub",
        "cloud_notes",
        "bulletin.gcp",
        "bulletin.workers",
        "bulletin.gateway",
        "bulletin.kubernetes",
        "web_search.ja",
        "web_search.en",
        "official_rss",
        "report_rss",
    }
)
_BULLETIN_ISSUERS = {
    "gcp": "Google Cloud",
    "workers": "Cloudflare",
    "gateway": "Cloudflare",
    "kubernetes": "Kubernetes",
}
# Official primary press sources only. Media outlets (CodeZine, Publickey) are NOT issuers.
_PRESS_OFFICIAL_ISSUERS = {
    "openai": "OpenAI",
    "deepmind": "Google DeepMind",
    "anthropic": "Anthropic",
    "github": "GitHub",
}
_PRESS_MEDIA_OUTLETS = frozenset({"codezine", "publickey"})
_ALLOWED_ISSUERS = (
    frozenset(ANNOUNCEMENTS.values())
    | frozenset(ORGANIZATIONS.values())
    | frozenset(_BULLETIN_ISSUERS.values())
    | frozenset(_PRESS_OFFICIAL_ISSUERS.values())
    | frozenset({"arXiv"})
)
_ALLOWED_MEDIA = frozenset({"paper", "official", "report", "model_card", "release_record"})
_ALLOWED_HOLD_REASONS = frozenset(
    {
        "DISCOVERY_PARTIAL",
        "AWAITING_PRIMARY",
        "EMPTY_UNCONFIRMED",
        "BUDGET_BLOCKED",
        "BILLING_BLOCKED",
        "AUTH_BLOCKED",
        "PURPOSE_DENIED",
        "STORE_UNAVAILABLE",
        "WINDOW_CLOSED",
        "PERMISSION_CHANGED",
        "MISSING_KEY",
        "ROUTE_BLOCKED",
        "RETRY_BLOCKED",
        "RESERVATION_CONFLICT",
        "OUTCOME_UNKNOWN",
        "USAGE_UNKNOWN",
        "COST_OVERRUN",
        "TIME_SLICE",
        "TEMPORARY_FAILURE",
        "INTERVAL",
        "FETCH_REFUSED",
        "FETCH_CONFIG_ERROR",
        "INVALID_FEED",
        "STALE_ISSUE",
        "EDITORIAL_PARTIAL",
        "REVIEW_OVERLAP",
        "EVIDENCE_REQUIRED",
        "OTHER",
    }
)
_LIST_URLS = frozenset(
    {
        publication_key(GCP).rstrip("/"),
        publication_key(CLOUD_PAGE).rstrip("/"),
        publication_key(CHART).rstrip("/"),
    }
)
_ALLOWED_ORIGINS = frozenset(supply.KINDS)
_APPROVED_STATES = frozenset({"APPROVED", "PUBLISHED"})

_ALIAS_MAP: dict[str, str] = {}
for _page, _post in RESEARCH_POSTS.items():
    _canon = publication_key(_page)
    _ALIAS_MAP[_canon] = _canon
    _ALIAS_MAP[publication_key(_post.model)] = _canon


class SupplyReportError(ValueError):
    """Error carrying only a fixed code, never raw input values."""

    def __init__(self, code: str) -> None:
        self.code = code if code.isupper() and code.replace("_", "").isalnum() else "INVALID_INPUT"
        super().__init__(self.code)


def _parse_day(value: object) -> date:
    if type(value) is not str or not _DATE_RE.fullmatch(value):
        raise SupplyReportError("INVALID_DATE_RANGE")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise SupplyReportError("INVALID_DATE_RANGE") from None
    if parsed.isoformat() != value:
        raise SupplyReportError("INVALID_DATE_RANGE")
    return parsed


def _non_neg_int(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _valid_day_str(value: object) -> str | None:
    if type(value) is not str or not _DATE_RE.fullmatch(value):
        return None
    try:
        return value if date.fromisoformat(value).isoformat() == value else None
    except ValueError:
        return None


def _valid_record_counts(raw: object) -> dict[str, int] | None:
    if type(raw) is not dict:
        return None
    if not (raw.keys() <= _RECORD_OUTCOMES):
        return None
    if any(type(v) is not int or v < 0 for v in raw.values()):
        return None
    return {k: raw[k] for k in sorted(raw)}


def _normalize_route(raw: object) -> str:
    if type(raw) is not str:
        return "unknown"
    if raw in _FIXED_ROUTES:
        return raw
    if match := _FEED_ROUTE_RE.fullmatch(raw):
        return match.group(1)
    return "unknown"


def _normalize_issuer(raw: object) -> str:
    if type(raw) is not str:
        return "unknown"
    text = raw.strip()
    return text if text in _ALLOWED_ISSUERS else "unknown"


def _normalize_medium(row: dict) -> str:
    release = row.get("release")
    if release is None:
        return "paper"
    if not isinstance(release, dict):
        return "unknown"
    rights = release.get("rights") if isinstance(release.get("rights"), dict) else {}
    kind = rights.get("source_kind")
    if type(kind) is str and kind in _ALLOWED_MEDIA:
        return kind
    if rights.get("record_grant"):
        return "release_record"
    press = rights.get("press")
    if type(press) is str and press in _PRESS_MEDIA_OUTLETS:
        return "report"
    if (
        rights.get("bulletin")
        or (type(press) is str and press in _PRESS_OFFICIAL_ISSUERS)
        or rights.get("rule_id")
    ):
        return "official"
    if rights.get("routes") == ["cloud_notes"]:
        return "official"
    return "unknown"


def _is_media_report(rights: dict) -> bool:
    press = rights.get("press")
    return rights.get("source_kind") == "report" or (
        type(press) is str and press in _PRESS_MEDIA_OUTLETS
    )


def _article_issuer(row: dict) -> str:
    release = row.get("release")
    item = row.get("item") if isinstance(row.get("item"), dict) else {}
    if release is None:
        return "arXiv"
    if not isinstance(release, dict):
        return "unknown"
    rights = release.get("rights") if isinstance(release.get("rights"), dict) else {}
    # Record-grant rows overwrite item.source/url with the dataset credit, so
    # original issuer cannot be recovered without an expired BRIEFS cache.
    if rights.get("record_grant"):
        return "unknown"
    # Never treat a news/media outlet as the announcement issuer. Only trust an
    # explicit allowlisted rights.issuer on media report items.
    if _is_media_report(rights):
        return _normalize_issuer(rights.get("issuer"))
    bulletin = rights.get("bulletin")
    if type(bulletin) is str and bulletin in _BULLETIN_ISSUERS:
        return _BULLETIN_ISSUERS[bulletin]
    press = rights.get("press")
    if type(press) is str and press in _PRESS_OFFICIAL_ISSUERS:
        return _PRESS_OFFICIAL_ISSUERS[press]
    if rights.get("routes") == ["cloud_notes"]:
        return "Google Cloud"
    url = item.get("url")
    if isinstance(url, str):
        found = recognized_issuer(url)
        if found in _ALLOWED_ISSUERS:
            return found
    return _normalize_issuer(item.get("source"))


def _candidate_issuer(entry: dict) -> str:
    if not isinstance(entry, dict):
        return "unknown"
    if entry.get("record_grant"):
        return "unknown"
    if _is_media_report(entry):
        return _normalize_issuer(entry.get("issuer"))
    bulletin = entry.get("bulletin")
    if type(bulletin) is str and bulletin in _BULLETIN_ISSUERS:
        return _BULLETIN_ISSUERS[bulletin]
    press = entry.get("press")
    if type(press) is str and press in _PRESS_OFFICIAL_ISSUERS:
        return _PRESS_OFFICIAL_ISSUERS[press]
    if entry.get("route") == "cloud_notes":
        return "Google Cloud"
    if entry.get("route") == "arxiv":
        return "arXiv"
    url = entry.get("url")
    if isinstance(url, str):
        found = recognized_issuer(url)
        if found in _ALLOWED_ISSUERS:
            return found
    return _normalize_issuer(entry.get("issuer"))


def _resolve_unique_label(values: set[str]) -> str:
    """Order-independent consensus: conflicting known labels become 'unknown'."""
    known = values - {"unknown"}
    return next(iter(known)) if len(known) == 1 else "unknown"


def _normalize_lecture(raw: object) -> str:
    if type(raw) is int and 1 <= raw <= 13:
        key = str(raw)
        return key if key in LECTURES else "unknown"
    if type(raw) is str and raw in LECTURES:
        return raw
    return "unknown"


def _normalize_topic(raw: object) -> str:
    if type(raw) is str and raw in TOPICS:
        return raw
    return "unknown"


def _normalize_hold_reason(raw: object) -> str:
    if type(raw) is str and raw in _ALLOWED_HOLD_REASONS:
        return raw
    return "OTHER"


def _extract_routes(row: dict) -> list[str]:
    raw_ids = row.get("discovery_source_ids")
    if isinstance(raw_ids, list | tuple) and raw_ids:
        return sorted({_normalize_route(r) for r in raw_ids})
    release = row.get("release")
    if release is None:
        return ["arxiv"]
    if isinstance(release, dict):
        rights = release.get("rights") if isinstance(release.get("rights"), dict) else {}
        if bulletin := rights.get("bulletin"):
            return [_normalize_route(f"bulletin.{bulletin}")]
        raw_routes = rights.get("routes")
        if isinstance(raw_routes, list | tuple) and raw_routes:
            return sorted({_normalize_route(r) for r in raw_routes})
    return ["unknown"]


def _identity_key(row: dict) -> tuple[str, str] | None:
    """Return a canonical #26 identity tuple, or None if identity is undetermined."""
    release = row.get("release")
    item = row.get("item") if isinstance(row.get("item"), dict) else {}
    url = item.get("url")
    if release is None:
        if isinstance(url, str) and url.startswith("https://arxiv.org/abs/"):
            return ("paper", publication_key(url))
        return None
    if not isinstance(release, dict):
        return None
    rights = release.get("rights") if isinstance(release.get("rights"), dict) else {}
    if rights.get("bulletin") == "gcp":
        avail = rights.get("availability")
        if (
            isinstance(avail, list | tuple)
            and len(avail) >= 2
            and type(avail[0]) is str
            and avail[0]
            and type(avail[1]) is str
            and avail[1]
        ):
            return ("gcp", f"{avail[0]}:{avail[1]}")
        return None
    decl_key = announcement_key(
        {
            "issuer": rights.get("issuer"),
            "product": rights.get("product"),
            "release": rights.get("release"),
            "date": rights.get("source_date") or rights.get("date"),
            "change": rights.get("change"),
        }
    )
    if rights.get("record_grant"):
        return ("decl", decl_key) if decl_key else None
    if isinstance(url, str) and url.startswith("https://"):
        base_url = url.split("#", 1)[0]
        canon_base = publication_key(base_url).rstrip("/")
        canon_full = publication_key(url)
        if canon_base in _LIST_URLS:
            return ("decl", decl_key) if decl_key else None
        if "#" in url:
            return ("url", canon_full)
        return ("url", _ALIAS_MAP.get(canon_full, canon_full))
    return ("decl", decl_key) if decl_key else None


def _row_id(row: dict) -> str | None:
    for key in ("sk", "id"):
        val = row.get(key)
        if type(val) is str and val:
            return val
    item = row.get("item")
    if isinstance(item, dict):
        val = item.get("id")
        if type(val) is str and val:
            return val
    return None


def _row_run_id(row: dict) -> str | None:
    for key in ("run_id", "grant"):
        val = row.get(key)
        if type(val) is str and val:
            return val
    return None


def _night_mode(night: dict) -> str | None:
    for key in ("mode", "purpose"):
        val = night.get(key)
        if type(val) is str:
            return val if val in _MODES else "invalid"
    return None


def _night_run_id(night: dict) -> str | None:
    for key in ("run_id", "grant"):
        val = night.get(key)
        if type(val) is str and val:
            return val
    return None


def _tally_news_for_day(
    day_str: str,
    run_id: str,
    news_rows: list[dict],
) -> dict[str, int] | None:
    """Count initial news rows for one day and run; return None on any malformed row."""
    counts = dict.fromkeys(supply.KINDS, 0)
    for row in news_rows:
        if _row_run_id(row) != run_id:
            continue
        np = row.get("night_pass")
        due = _valid_day_str(row.get("due"))
        np_day = _valid_day_str(np.get("day")) if isinstance(np, dict) else None
        if np_day == day_str:
            if due != day_str:
                return None
            origin = np.get("origin")
            if type(origin) is not str or origin not in _ALLOWED_ORIGINS:
                return None
            counts[origin] += 1
        elif due == day_str and "night_pass" in row:
            if not isinstance(np, dict) or np_day is None:
                return None
    return counts


def _copy_saved_initial(night: dict) -> dict[str, int] | None:
    raw = night.get("initial_supply")
    if type(raw) is not dict or set(raw) != set(supply.KINDS):
        return None
    if any(type(v) is not int or v < 0 for v in raw.values()):
        return None
    return {k: raw[k] for k in supply.KINDS}


def _measure_day_supply(
    day_str: str,
    night: dict | None,
    news_rows: list[dict],
    *,
    news_complete: bool,
    news_has_dup_ids: bool,
) -> dict:
    """Return per-day supply measurement separating missing, unrun, and unmeasured."""
    if night is None:
        return dict(
            day=day_str,
            night=None,
            mode=None,
            day_status="missing",
            supply_source=None,
            supply_consistent=None,
            saved_initial_supply=None,
            counts=None,
        )
    mode = _night_mode(night)
    run_id = _night_run_id(night)
    state = night.get("state")
    if state in _RUN_STATES_UNRUN:
        return dict(
            day=day_str,
            night=night,
            mode=mode if mode in _MODES else None,
            day_status="unrun",
            supply_source=None,
            supply_consistent=None,
            saved_initial_supply=_copy_saved_initial(night) if "initial_supply" in night else None,
            counts=None,
        )
    stages = pipeline.measured(night)
    if state not in ("DONE", "PARTIAL") or stages is None or mode not in _MODES or run_id is None:
        return dict(
            day=day_str,
            night=night,
            mode=mode if mode in _MODES else None,
            day_status="unmeasured",
            supply_source=None,
            supply_consistent=None,
            saved_initial_supply=_copy_saved_initial(night) if "initial_supply" in night else None,
            counts=None,
        )

    # Explicit initial_supply always takes precedence; never overwrite damaged data.
    if "initial_supply" in night:
        saved_copy = _copy_saved_initial(night)
        saved = supply.measured(night)
        if saved is None:
            return dict(
                day=day_str,
                night=night,
                mode=mode,
                day_status="unmeasured",
                supply_source="saved_invalid",
                supply_consistent=False,
                saved_initial_supply=saved_copy,
                counts=None,
            )
        # When complete, unique news is supplied, verify saved counts match the rows.
        consistent: bool | None = None
        if news_complete and not news_has_dup_ids:
            tallied = _tally_news_for_day(day_str, run_id, news_rows)
            consistent = tallied == saved
            if not consistent:
                return dict(
                    day=day_str,
                    night=night,
                    mode=mode,
                    day_status="unmeasured",
                    supply_source="saved_inconsistent",
                    supply_consistent=False,
                    saved_initial_supply=saved_copy,
                    counts=None,
                )
        status = "zero" if (saved["papers"] == 0 and saved["products"] == 0) else "measured"
        return dict(
            day=day_str,
            night=night,
            mode=mode,
            day_status=status,
            supply_source="saved",
            supply_consistent=consistent,
            saved_initial_supply=saved_copy,
            counts=saved,
        )

    if mode == "early":
        if stages["passed"] == 0 and news_complete and not news_has_dup_ids:
            tallied = _tally_news_for_day(day_str, run_id, news_rows)
            zero = supply.freeze({})
            if tallied == zero:
                return dict(
                    day=day_str,
                    night=night,
                    mode=mode,
                    day_status="zero",
                    supply_source="saved",
                    supply_consistent=True,
                    saved_initial_supply=None,
                    counts=zero,
                )
        return dict(
            day=day_str,
            night=night,
            mode=mode,
            day_status="unmeasured",
            supply_source=None,
            supply_consistent=False if news_complete and not news_has_dup_ids else None,
            saved_initial_supply=None,
            counts=None,
        )

    # mode == "daily" and "initial_supply" not in night
    if not news_complete or news_has_dup_ids:
        return dict(
            day=day_str,
            night=night,
            mode=mode,
            day_status="unmeasured",
            supply_source=None,
            supply_consistent=None,
            saved_initial_supply=None,
            counts=None,
        )
    tallied = _tally_news_for_day(day_str, run_id, news_rows)
    if tallied is None or sum(tallied.values()) != stages["passed"]:
        return dict(
            day=day_str,
            night=night,
            mode=mode,
            day_status="unmeasured",
            supply_source=None,
            supply_consistent=False,
            saved_initial_supply=None,
            counts=None,
        )
    status = "zero" if (tallied["papers"] == 0 and tallied["products"] == 0) else "measured"
    return dict(
        day=day_str,
        night=night,
        mode=mode,
        day_status=status,
        supply_source="reconstructed",
        supply_consistent=True,
        saved_initial_supply=None,
        counts=tallied,
    )


def _build_selection_by_issuer(
    dates: list[str],
    candidates: object,
    complete_flag: object,
) -> dict[str, int] | None:
    if complete_flag is not True or type(candidates) is not dict:
        return None
    if any(d not in candidates or type(candidates[d]) is not list for d in dates):
        return None
    counts: Counter[str] = Counter()
    for d in dates:
        for entry in candidates[d]:
            if not isinstance(entry, dict):
                return None
            counts[_candidate_issuer(entry)] += 1
    return {k: counts[k] for k in sorted(counts)}


def _aggregate_measured_diversity(
    news: list[dict],
    *,
    determinable: bool,
    measured_date_set: set[str],
    window_run_id: str | None,
    measured_days: int,
    total_days: int,
) -> tuple[dict, dict[str, int] | None, dict[str, int] | None]:
    """Aggregate issuer, medium, route, lecture, and topic counts without mutating inputs."""
    if not determinable:
        diversity = dict(
            scope="none",
            unique_identified_total=None,
            identified_known_issuer_total=None,
            unknown_issuer_count=None,
            unidentified_identity_count=None,
            total_unique_all=None,
            issuer_count=None,
            top_issuer=None,
            top_issuer_count=None,
            top_issuer_share=None,
            other_issuers_count=None,
            by_issuer=None,
            by_medium=None,
            by_route=None,
        )
        return diversity, None, None

    unique_announcements: dict[tuple[str, str], dict] = {}
    unidentified_auto = 0
    unidentified_rows: list[dict] = []
    lectures: Counter[str] = Counter()
    topics: Counter[str] = Counter()

    for row in news:
        due = _valid_day_str(row.get("due"))
        same_run = _row_run_id(row) == window_run_id
        np = row.get("night_pass")
        np_day = _valid_day_str(np.get("day")) if isinstance(np, dict) else None
        origin = np.get("origin") if isinstance(np, dict) else None
        is_initial_auto_measured = (
            due in measured_date_set
            and same_run
            and np_day == due
            and type(origin) is str
            and origin in ("papers", "products")
        )
        if not is_initial_auto_measured:
            continue
        ident = _identity_key(row)
        issuer = _article_issuer(row)
        medium = _normalize_medium(row)
        routes = _extract_routes(row)
        item = row.get("item") if isinstance(row.get("item"), dict) else {}
        lectures[_normalize_lecture(item.get("primary"))] += 1
        related = item.get("related")
        if isinstance(related, list | tuple):
            for rel in related:
                norm = _normalize_lecture(rel)
                if norm != "unknown":
                    lectures[norm] += 1
        topics[_normalize_topic(item.get("topic"))] += 1
        if ident is None:
            unidentified_auto += 1
            unidentified_rows.append(dict(routes=routes))
        else:
            slot = unique_announcements.get(ident)
            if slot is None:
                unique_announcements[ident] = dict(
                    issuers={issuer},
                    media={medium},
                    routes=set(routes),
                )
            else:
                slot["issuers"].add(issuer)
                slot["media"].add(medium)
                slot["routes"].update(routes)

    by_issuer_counter: Counter[str] = Counter()
    by_medium_counter: Counter[str] = Counter()
    by_route_counter: Counter[str] = Counter()
    for info in unique_announcements.values():
        by_issuer_counter[_resolve_unique_label(info["issuers"])] += 1
        by_medium_counter[_resolve_unique_label(info["media"])] += 1
        for r in info["routes"]:
            by_route_counter[r] += 1
    for info in unidentified_rows:
        for r in info["routes"]:
            by_route_counter[r] += 1

    known_issuer_counts = {k: v for k, v in by_issuer_counter.items() if k != "unknown"}
    known_issuer_total = sum(known_issuer_counts.values())
    unknown_issuer_count: int | None = by_issuer_counter.get("unknown", 0)
    if known_issuer_total > 0:
        top_issuer, top_issuer_count = min(
            known_issuer_counts.items(), key=lambda kv: (-kv[1], kv[0])
        )
        top_issuer_share: float | None = top_issuer_count / known_issuer_total
        other_issuers_count: int | None = known_issuer_total - top_issuer_count
    else:
        top_issuer = None
        top_issuer_count = 0
        top_issuer_share = None
        other_issuers_count = 0

    diversity = dict(
        scope="complete" if measured_days == total_days else "partial",
        unique_identified_total=len(unique_announcements),
        identified_known_issuer_total=known_issuer_total,
        unknown_issuer_count=unknown_issuer_count,
        unidentified_identity_count=unidentified_auto,
        total_unique_all=len(unique_announcements) + unidentified_auto,
        issuer_count=len(known_issuer_counts),
        top_issuer=top_issuer,
        top_issuer_count=top_issuer_count,
        top_issuer_share=top_issuer_share,
        other_issuers_count=other_issuers_count,
        by_issuer={k: by_issuer_counter[k] for k in sorted(by_issuer_counter)},
        by_medium={k: by_medium_counter[k] for k in sorted(by_medium_counter)},
        by_route={k: by_route_counter[k] for k in sorted(by_route_counter)},
    )
    lectures_out: dict[str, int] | None = {k: lectures[k] for k in sorted(lectures)}
    topics_out: dict[str, int] | None = {k: topics[k] for k in sorted(topics)}
    return diversity, lectures_out, topics_out


def build_report(payload: object) -> dict:
    """Validate input JSON object and return a sanitized supply-diversity report."""
    if type(payload) is not dict:
        raise SupplyReportError("INVALID_INPUT")
    start = _parse_day(payload.get("start_day"))
    end = _parse_day(payload.get("end_day"))
    length = (end - start).days + 1
    if length < 2:
        raise SupplyReportError("INVALID_DATE_RANGE")
    dates = [(start + timedelta(days=i)).isoformat() for i in range(length)]

    nights = payload.get("nights")
    news = payload.get("news")
    news_complete = payload.get("news_complete")
    if type(nights) is not dict or type(news) is not list or type(news_complete) is not bool:
        raise SupplyReportError("INVALID_INPUT")
    if any(not isinstance(row, dict) for row in news):
        raise SupplyReportError("INVALID_INPUT")

    issues = payload.get("issues", {})
    bulletins = payload.get("bulletins", {})
    reviews = payload.get("reviews", [])
    pending_verified = payload.get("pending_snapshot_verified", False)
    pending_day_raw = payload.get("pending_snapshot_day")
    if (
        type(issues) is not dict
        or type(bulletins) is not dict
        or type(reviews) is not list
        or type(pending_verified) is not bool
    ):
        raise SupplyReportError("INVALID_INPUT")
    pending_snapshot_day = _valid_day_str(pending_day_raw) if pending_verified else None
    if pending_verified and pending_snapshot_day not in set(dates):
        pending_snapshot_day = None

    # Detect duplicate/missing IDs across the news snapshot.
    seen_ids: set[str] = set()
    news_has_dup_ids = False
    published_on: dict[str, list] = defaultdict(list)
    for row in news:
        if named(grant := row.get("grant")) and (listed := published_day(row, grant)):
            published_on[listed].append(grant)
        rid = _row_id(row)
        if rid is None or rid in seen_ids:
            news_has_dup_ids = True
        else:
            seen_ids.add(rid)

    # First pass: inspect run modes, run IDs, and day-level measurements.
    modes_seen: set[str] = set()
    runs_seen: set[str] = set()
    day_results: list[dict] = []
    for day_str in dates:
        raw_night = nights.get(day_str)
        night = raw_night if type(raw_night) is dict else None
        if night is not None:
            m = _night_mode(night)
            if m is not None:
                modes_seen.add(m)
            rid = _night_run_id(night)
            if rid is not None:
                runs_seen.add(rid)
        day_results.append(
            _measure_day_supply(
                day_str,
                night,
                news,
                news_complete=news_complete,
                news_has_dup_ids=news_has_dup_ids,
            )
        )

    single_mode = len(modes_seen) == 1 and next(iter(modes_seen)) in _MODES
    window_mode = next(iter(modes_seen)) if single_mode else None
    single_run = len(runs_seen) == 1
    window_run_id = next(iter(runs_seen)) if single_run else None
    mixed_runs = len(modes_seen) > 1 or len(runs_seen) > 1
    any_inconsistent = any(d["supply_consistent"] is False for d in day_results)

    # Stage 1: Initial supply totals and strict mode-separated targets.
    measured_days = sum(d["counts"] is not None for d in day_results)
    missing_days = sum(d["day_status"] == "missing" for d in day_results)
    unrun_days = sum(d["day_status"] == "unrun" for d in day_results)
    unmeasured_days = sum(d["day_status"] == "unmeasured" for d in day_results)
    zero_days = sum(d["day_status"] == "zero" for d in day_results)
    saved_days = sum(d["supply_source"] == "saved" for d in day_results)
    reconstructed_days = sum(d["supply_source"] == "reconstructed" for d in day_results)

    supply_valid = not mixed_runs and single_mode and single_run and measured_days > 0
    if supply_valid:
        auto_papers: int | None = sum(
            d["counts"]["papers"] for d in day_results if d["counts"] is not None
        )
        auto_products: int | None = sum(
            d["counts"]["products"] for d in day_results if d["counts"] is not None
        )
        auto_total: int | None = auto_papers + auto_products
        assisted_total: int | None = sum(
            d["counts"]["assisted"] for d in day_results if d["counts"] is not None
        )
        five_with_three_days: int | None = sum(
            d["counts"] is not None
            and d["counts"]["products"] >= 3
            and d["counts"]["papers"] + d["counts"]["products"] >= 5
            for d in day_results
        )
        supply_scope = "complete" if measured_days == length else "partial"
    else:
        auto_papers = None
        auto_products = None
        auto_total = None
        assisted_total = None
        five_with_three_days = None
        supply_scope = "none"

    complete = (
        measured_days == length
        and news_complete
        and not news_has_dup_ids
        and single_mode
        and single_run
        and not any_inconsistent
    )
    daily_target_met = (
        (auto_total >= 21 and auto_products >= 14)
        if complete and length == 7 and window_mode == "daily" and auto_total is not None
        else None
    )
    early_week_met = (
        (five_with_three_days >= 6)
        if complete and length == 7 and window_mode == "early" and five_with_three_days is not None
        else None
    )

    # Stage 2: #26 deduplicated announcements, separated by issuer, medium, and route.
    date_set = set(dates)
    measured_date_set = {d["day"] for d in day_results if d["counts"] is not None}
    independent_news_valid = (
        news_complete and not news_has_dup_ids and not mixed_runs and single_mode and single_run
    )
    diversity_determinable = independent_news_valid and not any_inconsistent and measured_days > 0
    manual_or_followup_by_day: Counter[str] = Counter()
    approved_by_day: Counter[str] = Counter()
    carryover_by_day: dict[str, int | None] = dict.fromkeys(dates)

    if independent_news_valid:
        for row in news:
            due = _valid_day_str(row.get("due"))
            listed = _valid_day_str(row.get("listed"))
            state = row.get("state")
            same_run = _row_run_id(row) == window_run_id
            if same_run and due in date_set and state in _APPROVED_STATES:
                approved_by_day[due] += 1
            np = row.get("night_pass")
            np_day = _valid_day_str(np.get("day")) if isinstance(np, dict) else None
            origin = np.get("origin") if isinstance(np, dict) else None
            is_initial_auto = (
                due in date_set
                and same_run
                and np_day == due
                and type(origin) is str
                and origin in ("papers", "products")
            )
            if not is_initial_auto and same_run:
                target_day = due if due in date_set else (listed if listed in date_set else None)
                if target_day is not None and (
                    origin == "assisted" or "night_pass" not in row or (np_day and due != np_day)
                ):
                    manual_or_followup_by_day[target_day] += 1

        # Pending carryover only at the single verified snapshot day (never retroactively).
        if pending_snapshot_day is not None:
            carryover_by_day[pending_snapshot_day] = sum(
                1
                for row in news
                if _row_run_id(row) == window_run_id
                and (due := _valid_day_str(row.get("due"))) is not None
                and due < pending_snapshot_day
                and row.get("state") == "READY"
                and not row.get("expired")
                and "archived_at" not in row
            )

    diversity, lectures_out, topics_out = _aggregate_measured_diversity(
        news,
        determinable=diversity_determinable,
        measured_date_set=measured_date_set,
        window_run_id=window_run_id,
        measured_days=measured_days,
        total_days=length,
    )

    # Hold reasons from REVIEW (paper-side only in existing records).
    hold_reasons_by_day: dict[str, Counter[str]] = {d: Counter() for d in dates}
    for rev in reviews:
        if not isinstance(rev, dict):
            continue
        rday = _valid_day_str(rev.get("day"))
        if rday in hold_reasons_by_day and rev.get("state") == "HELD":
            hold_reasons_by_day[rday][_normalize_hold_reason(rev.get("reason"))] += 1

    # Daily breakdown.
    daily_rows: list[dict] = []
    ambiguous_overlap_total = 0
    overlap_seen_any = False
    for entry in day_results:
        day_str = entry["day"]
        night = entry["night"]
        counts = entry["counts"]
        raw_issue = issues.get(day_str)
        issue = raw_issue if isinstance(raw_issue, dict) else {}
        entries, _ = read_issue(issue, issue.get("grant") in published_on[day_str])
        published = None if entries is None else len(entries)
        raw_bul = bulletins.get(day_str)
        overlap_held: int | None = None
        if isinstance(raw_bul, dict) and _non_neg_int(raw_bul.get("overlap_count")) is not None:
            overlap_held = raw_bul["overlap_count"]
        elif (
            isinstance(night, dict) and _non_neg_int(night.get("bulletin_overlap_held")) is not None
        ):
            overlap_held = night["bulletin_overlap_held"]
        if overlap_held is not None:
            overlap_seen_any = True
            ambiguous_overlap_total += overlap_held
        record_counts = (
            _valid_record_counts(night["record_counts"])
            if isinstance(night, dict) and "record_counts" in night
            else None
        )
        unprocessed = (
            night.get("state")
            if isinstance(night, dict) and night.get("state") in _RUN_STATES_UNRUN
            else None
        )
        daily_rows.append(
            dict(
                day=day_str,
                mode=entry["mode"],
                day_status=entry["day_status"],
                supply_source=entry["supply_source"],
                supply_consistent=entry["supply_consistent"],
                saved_initial_supply=entry["saved_initial_supply"],
                papers=counts["papers"] if counts is not None else None,
                products=counts["products"] if counts is not None else None,
                assisted=counts["assisted"] if counts is not None else None,
                automatic_total=(counts["papers"] + counts["products"])
                if counts is not None
                else None,
                manual_or_followup=(
                    manual_or_followup_by_day[day_str] if independent_news_valid else None
                ),
                carryover_pending=carryover_by_day[day_str],
                approved=approved_by_day[day_str] if independent_news_valid else None,
                published=published,
                low_publication=(published <= 2) if published is not None else None,
                ambiguous_overlap_held=overlap_held,
                record_counts=record_counts,
                hold_reasons={
                    k: hold_reasons_by_day[day_str][k] for k in sorted(hold_reasons_by_day[day_str])
                },
                unprocessed_state=unprocessed,
            )
        )

    diversity["ambiguous_overlap_held_total"] = (
        ambiguous_overlap_total if overlap_seen_any else None
    )
    diversity["selection_by_issuer"] = _build_selection_by_issuer(
        dates,
        payload.get("selection_candidates"),
        payload.get("selection_candidates_complete"),
    )

    return dict(
        period=dict(start_day=start.isoformat(), end_day=end.isoformat(), days=length),
        mode=window_mode,
        mixed_runs=mixed_runs,
        news_complete=news_complete and not news_has_dup_ids,
        supply_scope=supply_scope,
        measured_days=measured_days,
        missing_days=missing_days,
        unrun_days=unrun_days,
        unmeasured_days=unmeasured_days,
        zero_days=zero_days,
        saved_days=saved_days,
        reconstructed_days=reconstructed_days,
        automatic_total=auto_total,
        automatic_papers=auto_papers,
        automatic_products=auto_products,
        assisted_total=assisted_total,
        five_with_three_days=five_with_three_days,
        daily_target_met=daily_target_met,
        early_week_met=early_week_met,
        diversity=diversity,
        lectures=lectures_out,
        topics=topics_out,
        days=daily_rows,
    )


def _fmt_opt(value: object) -> str:
    return "-" if value is None else str(value)


def _kv_table(heading: str, key_label: str, data: dict[str, int] | None) -> list[str]:
    lines = [f"### {heading}"]
    if data is None:
        lines.append("未判定（入力不完全・混在・矛盾のため算出不可）")
        return lines
    lines.extend([f"| {key_label} | 件数 |", "| --- | ---: |"])
    lines.extend([f"| {k} | {v} |" for k, v in data.items()])
    return lines


def render_markdown(report: dict) -> str:
    """Render sanitized summary tables in Markdown with counts and denominators."""
    p = report["period"]
    d = report["diversity"]
    share = (
        f"{d['top_issuer_share']:.1%} ({d['top_issuer_count']}/{d['identified_known_issuer_total']})"
        if d["top_issuer_share"] is not None
        else "null (0/0)"
        if d["identified_known_issuer_total"] == 0
        else "-"
    )
    lines = [
        "# 供給・発表元集計レポート",
        "",
        f"- 期間: {p['start_day']} 〜 {p['end_day']}（{p['days']}日）",
        f"- 運転種別: {_fmt_opt(report['mode'])}（混在: {report['mixed_runs']}）",
        f"- 供給観測範囲: {report['supply_scope']} / 測定日数: {report['measured_days']} / 欠測: {report['missing_days']} / 未実行: {report['unrun_days']} / 未測定・不正: {report['unmeasured_days']} / 測定済み0件: {report['zero_days']}",
        f"- 保存値日数: {report['saved_days']} / 復元値日数: {report['reconstructed_days']}",
        f"- 初回自動合計: {_fmt_opt(report['automatic_total'])}（論文 {_fmt_opt(report['automatic_papers'])}・ニュース {_fmt_opt(report['automatic_products'])}、突合用assisted {_fmt_opt(report['assisted_total'])}）",
        f"- 通常7日目標（合計21・ニュース14）: {_fmt_opt(report['daily_target_met'])}",
        f"- 本人用改善目標（5件以上・ニュース3件以上が6日以上）: {_fmt_opt(report['early_week_met'])}（達成日数 {_fmt_opt(report['five_with_three_days'])}）",
        "",
        "## 発表元の偏り（#26 重複除外後・目標用原稿数とは別集計）",
        "",
        f"- 観測範囲: {d['scope']}",
        f"- 同一性判明の固有発表数: {_fmt_opt(d['unique_identified_total'])}（発表元判明: {_fmt_opt(d['identified_known_issuer_total'])}・発表元不明: {_fmt_opt(d['unknown_issuer_count'])}）",
        f"- 同一性不明: {_fmt_opt(d['unidentified_identity_count'])} / 総到達数（不明含む）: {_fmt_opt(d['total_unique_all'])}",
        f"- 曖昧重複保留: {_fmt_opt(d['ambiguous_overlap_held_total'])}",
        f"- 発表元数: {_fmt_opt(d['issuer_count'])} / 最大発表元: {_fmt_opt(d['top_issuer'])} {share} / 最大以外: {_fmt_opt(d['other_issuers_count'])}",
        "",
        *_kv_table("発表元別", "発表元", d["by_issuer"]),
        "",
        *_kv_table("媒体別", "媒体", d["by_medium"]),
        "",
        *_kv_table("発見経路別（経路間で合算不可）", "経路", d["by_route"]),
        "",
        "## 日別内訳",
        "",
        "| 日付 | 状態 | 根拠 | 自動 | 論文 | ニュース | assisted | 手動/後続 | 繰越残 | 承認 | 掲載 | 重複保留 | record_counts |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for row in report["days"]:
        rc = (
            "null"
            if row["record_counts"] is None
            else (
                "{}"
                if not row["record_counts"]
                else ",".join(f"{k}:{v}" for k, v in row["record_counts"].items())
            )
        )
        lines.append(
            f"| {row['day']} | {row['day_status']} | {_fmt_opt(row['supply_source'])} | "
            f"{_fmt_opt(row['automatic_total'])} | {_fmt_opt(row['papers'])} | {_fmt_opt(row['products'])} | "
            f"{_fmt_opt(row['assisted'])} | {_fmt_opt(row['manual_or_followup'])} | {_fmt_opt(row['carryover_pending'])} | "
            f"{_fmt_opt(row['approved'])} | {_fmt_opt(row['published'])} | {_fmt_opt(row['ambiguous_overlap_held'])} | {rc} |"
        )
    return "\n".join(lines) + "\n"
