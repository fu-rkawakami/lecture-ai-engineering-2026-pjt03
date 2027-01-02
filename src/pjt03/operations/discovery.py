"""Optional daily discovery. Only the night job makes network requests."""

import re
from collections import defaultdict
from dataclasses import replace
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit

from pjt03.adapters.dynamo import Conflict
from pjt03.administration.policy import public_url
from pjt03.common.clock import JST, closed, earliest, ends_within, millis
from pjt03.common.config import Hold, Source, digest, encoded
from pjt03.common.rehearsal import bind_source_end
from pjt03.daily import early, funnel, pipeline
from pjt03.daily.calls import Pause
from pjt03.daily.desk import minute
from pjt03.daily.early import issue_date, opening
from pjt03.daily.harvest import DAILY_START, Harvest, HarvestError
from pjt03.daily.route_outcomes import recorded_outcome
from pjt03.discovery.board import _status, project, token
from pjt03.discovery.pipeline import Approval, Batch, Journal, reference
from pjt03.discovery.primary import Primary, safe_get
from pjt03.discovery.publishers import RESEARCH_POSTS, publication_key
from pjt03.discovery.runs import REQUESTS, Policy, Runs
from pjt03.discovery.search import Search, SearchPolicy, send_search
from pjt03.discovery.types import Invalid, clean_url
from pjt03.editorial.events import Announcement
from pjt03.editorial.selection import exact
from pjt03.operations import runtime

from .release_identity import add_aliases, covered, mark_overlap
from .source_kind import extra_fields, validate_source

BOARD = "DISCOVERY_BOARD"
EMPTY = Batch((), (), {}, {}, 0)

# Only settled, feed-specific failures can yield to independent product work.
_PAPER_FAILURES = frozenset(
    {"INVALID_FEED", "STALE_ISSUE", "FETCH_REFUSED", "TEMPORARY_FAILURE", "FETCH_CONFIG_ERROR"}
)


def _policies(plan):
    return tuple(
        Policy(r, plan["policy_id"], plan["until"], plan["min_interval_s"]) for r in plan["routes"]
    )


def configure(binding, data):
    exact(data, "routes policy_id until min_interval_s metadata search_bounds_verified")
    routes = data["routes"]
    if (
        binding["purpose"] not in ("daily", "early")
        or type(routes) is not list
        or not routes
        or any(type(r) is not str or r not in REQUESTS for r in routes)
        or len(routes) != len(set(routes))
        or type(data["policy_id"]) is not str
        or not re.fullmatch(r"[a-z0-9_-]{1,64}", data["policy_id"])
        or data["metadata"] is not True
        or data["search_bounds_verified"] is not ("web_search" in routes)
        or not ends_within(data["until"], binding["until"])
        or type(data["min_interval_s"]) is not int
        or not 1 <= data["min_interval_s"] <= 86400
    ):
        raise Hold("INVALID_PERMISSION")
    if "web_search" in routes and binding["until"] is None:
        # Its cost would be charged to the simulated day, so a manual run never allows it.
        raise Hold("PERMISSION_DENIED")
    binding.update(
        discovery_plan=data,
        discovery={p.route: p.fingerprint for p in _policies(data)},
        primary_approvals=[],
    )
    if "web_search" in routes:
        binding["web_search"] = SearchPolicy(131072, data["until"], True).fingerprint


def _deadline(day, purpose):
    return minute(day - timedelta(days=1), 18 if purpose == "early" else 19)


def _window(day, now, purpose):
    start = opening(purpose)
    return minute(day - timedelta(days=1), start.hour, start.minute) <= now < minute(day, 6, 45)


def _plan(store, binding, now):
    plan = binding.get("discovery_plan")
    if (
        not plan
        or binding.get("purpose") not in ("daily", "early")
        or "paused" in binding
        or "revoked" in binding
        or closed(now, binding["until"], plan["until"])
        or not runtime.live(store)
    ):
        return None
    return plan


def _journal(store, clock, day, permit, plan):
    search = None
    if "web_search" in plan["routes"]:
        search = Search(
            store,
            clock,
            day,
            permit.grant,
            permit.limit,
            lambda: runtime.credential("search"),
            policy=SearchPolicy(131072, plan["until"], plan["search_bounds_verified"]),
            send=send_search,
            budget_purpose="daily",
        )
    return Journal(
        Runs(store, clock, day, permit.grant, get=safe_get, search=search), permit, _policies(plan)
    )


def _allowed(url):
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    return not any(
        host == s or host.endswith("." + s) for s in ("arxiv.org", "twitter.com", "x.com")
    )


def _current(row, binding, plan, now):
    return (
        row.get("grant") == binding["grant"]
        and row.get("plan") == digest(encoded(plan))
        and row["expires_at"] * 1000 > millis(now)
    )


def _hidden(board, items):
    return [
        item
        for item in items
        if item["id"] not in board["refs"]
        and item["url"]
        and _allowed(item["url"])
        and not item["verified"]
        and "arxiv" not in item["routes"]
    ]


def overflow(journal, board, day):
    """Restore only this board's omitted release hints, never re-run discovery."""
    snapshot = board.get("overflow")
    if not snapshot:
        return [], {}
    policies = {p.route: p for p in journal.policies}
    rows = []
    for route, slot in snapshot["slots"]:
        if route not in policies or slot not in REQUESTS[route]:
            raise Hold("PERMISSION_CHANGED")
        result = journal.runs.read(policies[route], slot)
        if result.status != "DONE":
            raise Hold("PERMISSION_CHANGED")
        rows.append(result)
    batch = Batch(tuple(rows), (), {}, {}, 0)
    items = _hidden(board, project(batch, day, tuple(policies), limit=None)["items"])
    if digest(encoded(items)) != snapshot["checksum"]:
        raise Hold("EVIDENCE_CHANGED")
    references = (reference(h) for row in rows for h in row.items)
    refs = {token(ref): list(ref) for ref in references}
    mark_overlap(items, batch, journal.runs.store, journal.permit.grant)
    return [dict(i, reviewable=True) for i in items], refs


def _search_snapshot(batch, plan):
    if "web_search" not in plan["routes"]:
        return {}
    search_results = {}
    ref_langs = defaultdict(set)
    for lang in REQUESTS["web_search"]:
        rows = [r for r in batch.results if r.route == "web_search" and r.slot == lang]
        if not rows:
            search_results[lang] = dict(status="UNRECORDED", count=None, reason="")
            continue
        refs = {reference(hit) for r in rows for hit in r.items if hit.route == "web_search"}
        for ref in refs:
            ref_langs[ref].add(lang)
        search_results[lang] = recorded_outcome(
            dict(
                status=_status(rows),
                count=len(refs),
                reason=next((r.reason for r in rows if r.reason), ""),
            )
        )
    paper_search = {}
    for event in batch.events:
        if "arxiv" not in event.routes:
            continue
        langs = sorted(
            {
                lang
                for ref in batch.references.get(event.event_id, ())
                if ref[0] == "web_search"
                for lang in ref_langs.get(ref, ())
            }
        )
        if langs:
            paper_search[event.event_id] = langs
    return dict(
        search_results=search_results,
        search_refs={token(ref): sorted(langs) for ref, langs in sorted(ref_langs.items())},
        paper_search=paper_search,
    )


def _manual_papers_missing(store, binding, day, *, existing=None, events=None):
    """In manual runs only, trust EMPTY only when INBOX is DONE with count == 0."""
    from .owner_window import window

    if window(store) is None or binding.get("purpose") != "early":
        return False
    slot = (day - timedelta(days=1)).isoformat()
    run = store.get("INBOX#cs.IR", "RUN#" + slot)
    if (
        run.get("status") == "DONE"
        and run.get("grant") == binding.get("grant")
        and run.get("purpose") == "early"
        and run.get("day") == slot
        and run.get("count") == 0
    ):
        return False
    if events is not None:
        return (
            not events
            and not getattr(events, "held", 0)
            and not getattr(events, "source_failure", "")
        )
    if existing is None:
        return False
    arxiv = next(
        (r for r in existing.get("view", {}).get("routes", ()) if r.get("id") == "arxiv"), None
    )
    return bool(
        arxiv
        and arxiv.get("status") == "EMPTY"
        and existing.get("paper_failure") not in _PAPER_FAILURES
        and not existing.get("papers_failed")
        and not existing.get("papers_obtained")
    )


def _mark_arxiv_pending(routes):
    return [
        dict(route, status="PENDING") if route.get("id") == "arxiv" else route for route in routes
    ]


def discover(desk, day, papers):
    from .bulletin_updates import scopes as bulletin_scopes
    from .cloud_updates import scope as cloud_scope

    store = desk.store
    binding = store.get("SETUP", "READY")
    plan = _plan(store, binding, desk.now())
    if not plan:
        return papers()
    existing = store.get(BOARD, day.isoformat())
    stale_papers = _manual_papers_missing(store, binding, day, existing=existing)
    if existing and not existing.get("refresh_papers") and not stale_papers:
        if existing.get("paper_failure") in _PAPER_FAILURES:
            if not _current(existing, binding, plan, desk.now()):
                raise Hold("PERMISSION_CHANGED")
            return Harvest([], 0, source_failure=existing["paper_failure"])
        return papers()
    journal = _journal(store, desk.clock, day, desk.permit, plan)
    journal.runs.capture_records = bool(binding.get("record_grants")) and not existing
    error = None
    try:
        events = papers()
    except HarvestError as exc:
        if exc.reason not in _PAPER_FAILURES and exc.reason != "EMPTY_UNCONFIRMED":
            raise
        error = exc
        events = ()

    def cached(*args, **kwargs):
        if error:
            raise error
        return events

    try:
        batch = journal.prepare(load_papers=cached)
    except (Conflict, Hold) as exc:
        # Never let an optional route consume another RSS attempt or override an RSS failure.
        desk.permit.check(desk.now())
        if error:
            raise error from exc
        if isinstance(exc, Hold) and exc.reason in ("PURPOSE_DENIED", "WINDOW_CLOSED"):
            raise
        return events
    view = project(batch, day, plan["routes"], limit=None)
    from .candidate_view import mark_candidates

    all_items = view["items"]
    view["items"] = [dict(item) for item in all_items[:100]]
    refs = {token(ref): list(ref) for ref in batch.held}
    missing_papers = error is None and _manual_papers_missing(store, binding, day, events=events)
    if missing_papers:
        view["routes"] = _mark_arxiv_pending(view["routes"])
    row = dict(
        pk=BOARD,
        sk=day.isoformat(),
        view=view,
        refs={},
        requests=[],
        grant=desk.permit.grant,
        plan=digest(encoded(plan)),
        refresh_papers=bool(error) or missing_papers,
        expires_at=earliest(plan["until"], millis(minute(day, 6, 45))) // 1000,
        **_search_snapshot(batch, plan),
    )
    if not error and not missing_papers:
        row.update(papers_obtained=len(events), papers_held=getattr(events, "held", 0))
        failure = getattr(events, "source_failure", "")
        if failure in _PAPER_FAILURES:
            row["papers_failed"] = failure
    if existing:
        if not _current(existing, binding, plan, desk.now()):
            raise Hold("PERMISSION_CHANGED")
        row["revision"] = existing["revision"]
    mark_candidates(view["items"], batch, desk, day=day)
    mark_overlap(view["items"], batch, store, desk.permit.grant)
    for item in view["items"]:
        item["reviewable"] = item["id"] in refs and _allowed(item["url"])
        if item["reviewable"]:
            row["refs"][item["id"]] = refs[item["id"]]
    while len(encoded(row)) > 245000 and view["items"]:
        row["refs"].pop(view["items"].pop()["id"], None)
    # Keep the dashboard bounded. A rule added before cutoff may still match
    # any omitted product. Store only the successful slots and a snapshot digest.
    hidden = _hidden(row, all_items)
    if hidden:
        row["overflow"] = dict(
            slots=[
                [r.route, r.slot]
                for r in batch.results
                if r.route != "arxiv" and r.status == "DONE"
            ],
            checksum=digest(encoded(hidden)),
        )
    from .record_updates import snapshot

    pinned = snapshot(desk, day, binding, row, batch, journal.runs.records)
    if "record_counts" in existing:
        row["record_counts"] = existing["record_counts"]
    if existing.get("record_versions"):
        row["record_versions"] = existing["record_versions"]
    if (error and error.reason == "EMPTY_UNCONFIRMED") or missing_papers:
        row["pending_empty"] = True
    if existing.get("requests"):
        # The product board stays open while the empty paper feed is retried.
        # Product hits are immutable for this issue. Keep their exact refs and any
        # recorded decisions, replacing only the paper side of the board.
        old = existing["view"]
        previous = [i for i in old["items"] if "arxiv" not in i["routes"]]
        papers_only = [i for i in view["items"] if "arxiv" in i["routes"]]
        view["items"] = (previous + papers_only)[:100]
        row.update(requests=existing["requests"], refs=existing["refs"])
        row.pop("overflow", None)
        if "overflow" in existing:
            row["overflow"] = existing["overflow"]
        if len(encoded(row)) > 330000:
            raise Hold("INVALID_PERMISSION")
    proceed = (
        error is not None
        and error.reason in _PAPER_FAILURES
        and not error.retry_at
        and (
            "overflow" in row
            or any(i["reviewable"] for i in view["items"])
            or cloud_scope(binding, day) is not None
            or bool(bulletin_scopes(binding, day))
            or (
                binding.get("purpose") == "early"
                and any(
                    rule.get("discover_from_feed") is True
                    for rule in binding.get("feed_rules", {}).values()
                )
            )
        )
    )
    if proceed:
        row.update(refresh_papers=False, paper_failure=error.reason)
    desk.permit.check(desk.now())
    try:
        if pinned:
            store.commit(
                row, pinned, active_grant=desk.permit.grant, setup_revision=binding["revision"]
            )
        else:
            store.commit(row, active_grant=desk.permit.grant)
    except Conflict:
        desk.permit.check(desk.now())
        # Reload the winning board on the next wake, never overwrite its requests.
        raise Pause("STORE_CONFLICT") from None
    if proceed:
        return Harvest([], 0, source_failure=error.reason)
    if error:
        raise error
    return events


def _next_start(day, purpose, until):
    # issue_date advances at the opening bell, so its date is the next regular start.
    start = datetime.combine(day, opening(purpose), JST)
    if purpose == "early":
        start = max(start, early.FIRST_RUN)
    else:
        start = max(
            start, datetime.combine(DAILY_START.astimezone(JST).date(), opening(purpose), JST)
        )
    return None if closed(start, until) else start.isoformat()


def _recent_nights(store, previous):
    # The latest day often suffices. Only fetch older counters if we need them.
    if latest := store.get("NIGHT", previous.isoformat()):
        yield latest
    yield from store.recent_days("NIGHT", previous - timedelta(days=1), 6)


def _last_outcomes(store, binding, plan, previous):
    # Never reopen an expired candidate board. Only use its retained counters.
    # Skip days without a run, but never cross a grant or plan change.
    fingerprint = digest(encoded(plan))
    run, snapshot = {}, {}
    for candidate in _recent_nights(store, previous):
        if candidate.get("grant") != binding["grant"] or candidate.get("route_plan") != fingerprint:
            break
        if not run:
            run = candidate
        progress = candidate.get("discovery_progress")
        if isinstance(progress, dict) and progress.get("day") == candidate["sk"]:
            snapshot = candidate
            break
    if not run:
        return {}, {}
    result = {}
    for route in plan["routes"]:
        value = run.get("route_outcomes", {}).get(route, {})
        status, count = value.get("status"), value.get("count")
        if status == "HELD":
            count = None
        elif status not in ("DONE", "EMPTY", "PARTIAL") or type(count) is not int or count < 0:
            continue
        result[route] = dict(day=run["sk"], status=status, count=count)
        dated = run.get("durability_dated_count")
        if (
            route == "durability"
            and type(dated) is int
            and type(count) is int
            and 0 <= dated <= count
        ):
            result[route]["dated_count"] = dated
    return result, snapshot


def dashboard(store, clock):
    now = clock.now().astimezone(JST)
    purpose = store.settings.purpose
    day = issue_date(now, purpose)
    binding = store.get("SETUP", "READY")
    plan = _plan(store, binding, now)
    hours = early.freshness_hours(day)
    if not plan:
        return dict(
            project(EMPTY, day, ()),
            freshness_hours=hours,
            can_register=False,
            window_open=False,
            next_at=None,
        )

    from .feed_rules import view

    permit = runtime.active(store, now)
    opened = _window(day, now, purpose) and (purpose != "early" or now >= early.FIRST_RUN)
    previous = day if not opened else day - timedelta(days=1)
    last, snapshot = _last_outcomes(store, binding, plan, previous)
    progress = snapshot.get("discovery_progress")
    report = dict(
        project(EMPTY, day, plan["routes"]),
        **view(binding),
        freshness_hours=hours,
        window_open=opened,
        next_at=_next_start(
            day,
            purpose,
            earliest(permit.until, plan["until"], binding["until"], runtime.ends_at(store)),
        ),
        can_register=False,
    )
    if opened:
        row = store.get(BOARD, day.isoformat())
        if _current(row, binding, plan, now):
            routes = row["view"]["routes"]
            if _manual_papers_missing(store, binding, day, existing=row):
                routes = _mark_arxiv_pending(routes)
            report.update(
                {key: row["view"][key] for key in ("items", "total")},
                routes=routes,
                draft_until=_deadline(day, purpose).isoformat(),
                can_draft=now < _deadline(day, purpose) and not row.get("ranked"),
                can_register=(not row["refresh_papers"] or bool(row.get("pending_empty")))
                and len(row["requests"]) < 10,
            )
            from .candidate_view import present, restore_publisher_flags

            if report["can_draft"] and report["can_register"]:
                restore_publisher_flags(report, row, binding, permit, store, day, now)
                prior = _prior_publications(store, permit)
                for item in report["items"]:
                    if not item["verified"] and publication_key(item["url"]) in prior:
                        item.update(reason="AUTO_DUPLICATE", reviewable=False)
            present(report, row, binding, day)
            progress = row.get("progress") or progress
    report["active_stops"] = {}
    for stop in store.query("PROBE_STOP", ""):
        key = stop.get("sk")
        if stop.get("stopped") is True and key in (
            "openai",
            "google",
            "web_search",
            "dev_openai",
            "dev_google",
            "dev_web_search",
        ):
            code = stop.get("reason")
            report["active_stops"][key] = (
                code
                if code in ("AUTH_BLOCKED", "BILLING_BLOCKED", "COST_OVERRUN")
                else "ROUTE_BLOCKED"
            )
    current = store.get("NIGHT", day.isoformat())
    fingerprint = digest(encoded(plan))
    if current.get("grant") == binding["grant"] and (
        current.get("route_plan") == fingerprint
        or (
            "route_plan" not in current and current.get("state") in ("RUNNING", "WAITING", "FAILED")
        )
    ):
        report["processing"] = funnel.processing(current, day.isoformat())
    elif not current:
        report["processing"] = funnel.processing({}, day.isoformat())
    if progress:
        report["progress"] = progress
        if progress.get("day") == day.isoformat():
            snapshot = current
        if (
            snapshot.get("grant") == binding["grant"]
            and snapshot.get("route_plan") == fingerprint
            and snapshot.get("discovery_progress") == progress
        ):
            report["funnel"] = dict(day=progress["day"], counts=funnel.counts(snapshot))
    report["routes"] = [
        dict(route, last_outcome=last[route["id"]]) if route["id"] in last else route
        for route in report["routes"]
    ]
    return report


def _approval(data, refs):
    official = data["official"]
    feed = data["feed"]
    kind = "hub_card" if data.get("hub_card") else "rss" if feed else "page"
    source = Source(
        data.get("source_kind", "official"),
        feed or official,
        enabled=True,
        allow_fetch=True,
        allow_metadata=True,
        allow_model_input=True,
        allow_body_hash=kind != "rss",
        allow_description_hash=kind == "rss",
        policy_id=digest(
            encoded(
                [data["basis"], data["source_name"]] if "source_kind" in data else data["basis"]
            )
        ),
        expires_at=data["expires"],
        reviewed_on=data["reviewed"],
        min_interval_s=data["interval"],
    )
    announcement = Announcement(
        data["issuer"],
        data["product"],
        date.fromisoformat(data["date"]),
        data["release"],
        data["change"],
        official,
        publisher=data.get("source_name"),
    )
    return Approval(
        Primary(source, announcement, kind),
        tuple(tuple(refs[i]) for i in data["ids"]),
        rule_id=data.get("rule_id"),
    )


def _validate(data, day, refs):
    opt_in = "draft" in data
    exact(
        data,
        "day ids official feed issuer product release change date basis interval confirmed"
        + (" draft draft_basis" if opt_in else "")
        + extra_fields(data),
    )
    validate_source(data)
    if opt_in and data["draft"] is not True:
        raise Hold("INVALID_PERMISSION")
    ids = data["ids"]
    if (
        data["day"] != day.isoformat()
        or data["confirmed"] is not True
        or type(ids) is not list
        or not 1 <= len(ids) <= 5
        or any(type(i) is not str or i not in refs for i in ids)
        or len(ids) != len(set(ids))
        or type(data["interval"]) is not int
        or not 1 <= data["interval"] <= 86400
    ):
        raise Hold("INVALID_PERMISSION")
    for k in ("issuer", "product", "release", "change"):
        s = data[k]
        if type(s) is not str or not 1 <= len(s) <= 120 or not s.strip() or not s.isprintable():
            raise Hold("INVALID_PERMISSION")
    try:
        announced = date.fromisoformat(data["date"])
        if (
            not early.discovery_start(day, timezone_margin=True) <= announced <= day
            or announced.isoformat() != data["date"]
        ):
            raise ValueError
        for k in ("official", "feed", "basis") + (("draft_basis",) if opt_in else ()):
            if k == "feed" and data[k] == "":
                continue
            url = public_url(data[k])
            if len(url) > 1024 or clean_url(url) != url or not _allowed(url):
                raise ValueError
            data[k] = url
    except TypeError, ValueError:
        raise Hold("INVALID_PERMISSION") from None


def _prior_publications(store, permit):
    """Check current owner features and daily releases without changing legacy IDs."""
    urls = set()
    if permit.purpose == "early":
        from .products import PK, SK

        batch = store.get(PK, SK)
        records = batch.get("records")
        if batch.get("grant") == permit.grant and isinstance(records, dict):
            for fingerprint, row in records.items():
                item = row.get("item") if isinstance(row, dict) else None
                # The feature desk still reports corruption. An untrusted
                # record cannot suppress unrelated daily drafts.
                if (
                    isinstance(item, dict)
                    and isinstance(item.get("sources"), dict)
                    and digest(encoded(item)) == fingerprint
                ):
                    urls.update(u for u in item["sources"].values() if isinstance(u, str))
    identities = set()
    for row in store.query("NEWS", ""):
        if row.get("grant") == permit.grant and "release" in row:
            urls.add(row["item"]["url"])
            rights = row["release"].get("rights", {})
            if key := rights.get("announcement_key"):
                identities.add(key)
            if comparison := rights.get("coverage_key"):
                identities.add(comparison)
            if original := rights.get("original"):
                urls.add(original)
    prior = {publication_key(url) for url in urls}
    add_aliases(prior)
    return prior | identities


def register(store, clock, data):
    now = clock.now().astimezone(JST)
    day = issue_date(now, store.settings.purpose)
    binding = store.get("SETUP", "READY")
    plan = _plan(store, binding, now)
    if not plan or not _window(day, now, store.settings.purpose):
        raise Hold("WINDOW_CLOSED")
    permit = runtime.active(store, now)
    row = store.get(BOARD, day.isoformat())
    if (
        not _current(row, binding, plan, now)
        or (row["refresh_papers"] and not row.get("pending_empty"))
        or len(row["requests"]) >= 10
    ):
        raise Hold("PERMISSION_CHANGED")
    _validate(data, day, row["refs"])
    req = dict(data, reviewed=now.date().isoformat(), expires=row["expires_at"] * 1000)
    a = _approval(req, row["refs"])
    if post := RESEARCH_POSTS.get(data["official"]):
        matches = [i for i in row["view"]["items"] if i["id"] in data["ids"]]
        if (
            not post.accepts(a.primary)
            or len(a.refs) != 1
            or a.refs[0][0] != "hf_hub"
            or len(matches) != 1
            or not matches[0]["reviewable"]
            or matches[0]["verified"]
            or not post.identifies(matches[0])
            or token(a.refs[0]) != matches[0]["id"]
        ):
            raise Hold("INVALID_PERMISSION")
    if (
        a.event_id in permit.excluded
        or covered(data, _prior_publications(store, permit), row["requests"])
        or any(set(r["ids"]).intersection(data["ids"]) for r in row["requests"])
    ):
        raise Hold("PURPOSE_DENIED")
    if data.get("draft"):
        if now >= _deadline(day, permit.purpose) or row.get("ranked"):
            raise Hold("WINDOW_CLOSED")
        from pjt03.operations.releases import grant_draft

        grant_draft(binding, req, a, plan, day, permit)
    binding["primary_approvals"].append(a.fingerprint)
    row["requests"].append(dict(req, status="PENDING"))
    for item in row["view"]["items"]:
        if item["id"] in data["ids"]:
            item.update(reason="AWAITING_VERIFICATION", reviewable=False)
    if len(encoded(row)) > 330000:
        raise Hold("INVALID_PERMISSION")
    permit.check(clock.now())
    store.commit(binding, row)


def verify_pending(desk, day):
    store = desk.store
    binding = store.get("SETUP", "READY")
    plan = _plan(store, binding, desk.now())
    if not plan:
        return
    row = store.get(BOARD, day.isoformat())
    if not _current(row, binding, plan, desk.now()):
        return
    request = next(
        (r for r in row["requests"] if r["status"] == "PENDING" and not r.get("draft")), None
    )
    if not request:
        return
    journal = _journal(store, desk.clock, day, desk.permit, plan)
    a = _approval(request, row["refs"])
    # Claim the request before I/O. An interrupted call is never silently replayed.
    request["status"] = "STARTED"
    view = row["view"]
    matches = [i for i in view["items"] if i["id"] in request["ids"]]
    for item in matches:
        item["reason"] = "OUTCOME_UNKNOWN"
    store.commit(row, active_grant=desk.permit.grant)
    try:
        event = journal.resolve_evidence(a)
        journal.editorial_inputs(event, "select", approval=a)
        reason = ""
    except (Hold, Invalid, OSError) as exc:
        reason = exc.reason if isinstance(exc, Hold) else "INVALID_PRIMARY"
        event = None
    # Merge any other registrations made during the fetch. Only retry the database write.
    for _ in range(3):
        desk.permit.check(desk.now())
        row = store.get(BOARD, day.isoformat())
        if not _current(row, binding, plan, desk.now()):
            return
        current = next((r for r in row["requests"] if r == request), None)
        if current is None:
            return
        _finish(row["view"], current, event, reason, a, "")
        try:
            store.commit(row, active_grant=desk.permit.grant)
            return
        except Conflict:
            continue
    raise Conflict()


def _finish(view, request, event, reason, a, draft_status):
    matches = [i for i in view["items"] if i["id"] in request["ids"]]
    if reason:
        request["status"] = "PENDING" if reason == "INTERVAL" else "HELD"
        for item in matches:
            item["reason"] = reason
    else:
        request["status"] = draft_status or "VERIFIED"
        for route in view["routes"]:
            route["held"] -= sum(route["id"] in m["routes"] for m in matches)
        view["items"] = [
            dict(
                id=a.event_id,
                title=event.lead.title,
                url=event.lead.url,
                routes=list(event.routes),
                attribution=" / ".join(
                    sorted({m["attribution"] for m in matches if m["attribution"]})
                ),
                reason=draft_status,
                automatic="rule_id" in request,
                reviewable=False,
                verified=True,
            )
        ] + [i for i in view["items"] if i not in matches]
        view["total"] -= len(matches) - 1


def collect_releases(desk, day, papers):
    """One selection window. Never fetch an official page solely from a discovery hit."""
    from pjt03.operations.releases import ReleaseCalls

    store = desk.store
    binding = store.get("SETUP", "READY")
    plan = _plan(store, binding, desk.now())
    if not plan:
        return [], {}, {}
    board = store.get(BOARD, day.isoformat())
    if not _current(board, binding, plan, desk.now()):
        return [], {}, {}
    cutoff = _deadline(day, desk.permit.purpose)
    if desk.now() < cutoff and (
        any(i["reviewable"] for i in board["view"]["items"])
        or board["requests"]
        or board.get("overflow")
        or board.get("record_versions")
    ):
        raise Pause("AWAITING_PRIMARY", millis(cutoff))

    # Snapshot resume reconstructs the paper from saved evidence only. Retain the
    # validated cross-route signal without copying search text into model input.
    routes = {
        i["id"]: tuple(i["routes"])
        for i in board["view"]["items"]
        if i.get("verified") and "arxiv" in i["routes"]
    }
    for index, paper in enumerate(papers):
        if paper.event_id in routes:
            papers[index] = replace(paper, routes=routes[paper.event_id])

    journal = _journal(store, desk.clock, day, desk.permit, plan)
    products, calls, cache = [], {}, {}
    prior = _prior_publications(store, desk.permit)
    if desk.now() >= cutoff:
        from .feed_rules import apply_rules

        apply_rules(desk, journal, board, binding, day, cache, prior=prior)
    for req in board["requests"]:
        if not req.get("draft") or req["status"] not in ("PENDING", "VERIFIED_DRAFT"):
            continue
        a = _approval(req, board["refs"])
        if store.get("NEWS", a.event_id):
            continue
        if covered(req, prior):
            _finish(board["view"], req, None, "AUTO_DUPLICATE", a, "")
            store.commit(board, active_grant=desk.permit.grant, setup_revision=binding["revision"])
            continue
        pending = req["status"] == "PENDING"
        pin = store.get(f"EVIDENCE#{day}", a.event_id) if not pending else {}
        if pending:
            req["status"] = "STARTED"
            for item in board["view"]["items"]:
                if item["id"] in req["ids"]:
                    item["reason"] = "OUTCOME_UNKNOWN"
            store.commit(board, active_grant=desk.permit.grant)
        try:
            if not pending and not pin.get("version"):
                raise Hold("EVIDENCE_REQUIRED")
            bind_source_end(a.event_id, board.get("retention_until"))
            event = journal.resolve_evidence(a, cache=cache, expected_version=pin.get("version"))
            invoke = ReleaseCalls(desk, day, journal, a, req["rights"])
            invoke.validate(event, desk.now())
        except (Hold, Invalid, OSError) as exc:
            reason = exc.reason if isinstance(exc, Hold) else "INVALID_PRIMARY"
            if pending:
                _finish(board["view"], req, None, reason, a, "")
                req["status"] = "HELD"
            else:
                _outcome(board, req, "DRAFT_HELD")
        else:
            if pending:
                _finish(board["view"], req, event, "", a, "VERIFIED_DRAFT")
            products.append(event)
            calls[event.event_id] = invoke
        store.commit(board, active_grant=desk.permit.grant)
    if board.get("record_versions"):
        from .record_updates import collect

        briefs, senders = collect(desk, day, board, prior)
        products.extend(briefs)
        calls.update(senders)
    from pjt03.daily.source_links import lookup

    links = {e.event_id: lookup(board, e.event_id, None) for e in papers}
    links.update(
        {
            eid: lookup(board, eid, sender.rights, rules=binding.get("feed_rules", {}))
            for eid, sender in calls.items()
        }
    )
    return products, calls, links


def _outcome(board, req, status, result=None):
    req["status"] = status
    if status == "DRAFT_HELD" and result and result.get("reason") == "ARTICLE_OUTPUT_LIMIT":
        req["generation_reason"] = "ARTICLE_OUTPUT_LIMIT"
    if result and "repair_comparison" in result:
        req["repair_comparison"] = result["repair_comparison"]
    for item in board["view"]["items"]:
        if item["id"] == req["rights"]["event"]:
            item["reason"] = status
            for key in ("check_origin", "check_reason", "premise_check"):
                item.pop(key, None)
            if (
                status == "DRAFT_HELD"
                and result
                and result.get("check_origin") in ("judge", "validation")
            ):
                item.update(check_origin=result["check_origin"], check_reason=result["reason"])
                if pipeline.premise_summary(
                    result["reason"], result["check_origin"], result.get("premise_check")
                ):
                    item["premise_check"] = result["premise_check"]


def held_reviews(store, clock):
    """Read only the current, permitted board. Do not add products to paper audits."""
    board = dashboard(store, clock)
    return [
        dict(
            day=board["day"],
            title=item["title"],
            state="HELD",
            reason=item["check_reason"],
            check_origin=item["check_origin"],
            **pipeline.premise_view(item, item["check_reason"]),
        )
        for item in board["items"]
        if item.get("reason") == "DRAFT_HELD"
        and item.get("check_reason")
        and item.get("check_origin") in ("judge", "validation")
    ]


def finish_batch(desk, day, rows, received, fresh):
    board = desk.store.get(BOARD, day.isoformat())
    if board.get("grant") != desk.permit.grant:
        return 0
    unresolved = 0
    results = {r["event_id"]: r for r in rows}
    for req in [*board["requests"], *board.get("record_drafts", {}).values()]:
        if req.get("draft") and req["status"] in ("STARTED", "HELD"):
            # A previous worker may have died after claiming the external call.
            # Keep OUTCOME_UNKNOWN visible. Never issue another request for it.
            unresolved += 1
        if req["status"] != "VERIFIED_DRAFT":
            continue
        eid = req["rights"]["event"]
        r = results.get(eid, {})
        if desk.store.get("NEWS", eid).get("due") == day.isoformat():
            status = "DRAFT_REVIEW"
        elif r.get("reason") == "DRAFT_LIMIT":
            status = "DRAFT_LIMIT"
        elif r.get("status") == "EXCLUDED":
            status = "DRAFT_EXCLUDED"
        else:
            status = "DRAFT_HELD"
        _outcome(board, req, status, r)
    if not board.get("ranked"):
        from .candidate_view import progress

        # The row sort key is the event id. The original due date never moves on carry.
        reached = {r["sk"] for r in desk.rows() if r["due"] == day.isoformat()}
        board["progress"] = progress(board, rows, reached, received, fresh)
        board["ranked"] = True
        desk.store.commit(board, active_grant=desk.permit.grant)
    return unresolved
