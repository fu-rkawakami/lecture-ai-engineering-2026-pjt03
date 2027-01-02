"""Single scheduler entry. It never serves HTTP or decides on behalf of the editor."""

from collections import Counter
from datetime import date, time, timedelta
from fractions import Fraction
from uuid import uuid4

from pjt03.adapters.dynamo import Conflict
from pjt03.common.clock import CANDIDATE_END, CANDIDATE_START, JST, closed, millis
from pjt03.common.config import DailyLedger, OperationsLedger
from pjt03.common.rehearsal import policy_day
from pjt03.daily import (
    early,
    funnel,
    pipeline,
    policy,
    quality,
    route_outcomes,
    source_links,
    source_outcomes,
    supply,
)
from pjt03.daily.calls import Calls, Pause, daily_limits, paper_check_cap
from pjt03.daily.desk import Desk, minute, occupied
from pjt03.daily.harvest import DAILY_START, EXTENDED_END, HarvestError
from pjt03.daily.inbox import collect
from pjt03.daily.read_model import is_article_stopped, legacy_article_days
from pjt03.daily.retention import expire
from pjt03.daily.revision import recheck
from pjt03.daily.web_check import check_delivery, confirmed_at, verify
from pjt03.editorial.paper_pilot import GROUNDED_EDITION, REWRITE_INPUT, edit_events
from pjt03.editorial.selection import Hold
from pjt03.run_control.costs import (
    MAX_DRAFT_EVENTS,
    NEON,
    SOL,
    budget_purpose_for_store,
    budgeted_supply,
    can_repair,
    editorial_route,
    owner_window_supply,
    retry_waiting,
    started_draft_events,
)
from pjt03.run_control.policy import LEASE_MS

TECHNICAL = {
    "OUTCOME_UNKNOWN",
    "AUTH_BLOCKED",
    "BILLING_BLOCKED",
    "BUDGET_BLOCKED",
    "RETRY_BLOCKED",
    "TEMPORARY_FAILURE",
    "ROUTE_BLOCKED",
    "RESERVATION_CONFLICT",
    "COST_OVERRUN",
    "USAGE_UNKNOWN",
    "ALREADY_SETTLED",
    "MISSING_KEY",
}


def _permit_active(store, permit, clock):
    permit.check(clock.now())
    binding = store.get("SETUP", "READY")
    if (
        binding.get("grant") != permit.grant
        or binding.get("purpose") != permit.purpose
        or binding.get("revoked")
    ):
        raise Hold("PERMISSION_CHANGED")


def retryable(previous, day):
    return not previous or (previous["day"] < day and previous.get("reason") in TECHNICAL)


def _product_preference(desk, day, run, calls):
    """Choose automatic releases once, after all selection checks."""
    if not (
        desk.store.settings == OperationsLedger("early") and policy_day(day) >= date(2026, 12, 24)
    ):
        return None
    automatic = {
        eid
        for eid, handler in calls.items()
        if supply.origin({"rights": handler.rights}) == "products"
    }
    if not automatic:
        return None

    def preferred(ordered_ids):
        if "preferred_products" not in run:
            if millis(desk.now()) >= run["until"]:
                raise Pause("TIME_SLICE")
            desk.check(desk.now())
            # The NIGHT revision pins these choices across interruptions. A
            # completed, withdrawn or held product never promotes another one.
            target = 3 if budgeted_supply(desk.store.settings, day) else 2
            run["preferred_products"] = [i for i in ordered_ids if i in automatic][:target]
            desk.store.commit(run, active_grant=desk.permit.grant)
        return automatic.intersection(run["preferred_products"])

    return preferred


def _night(desk, day):
    key = day.isoformat()
    store = desk.store
    permit = desk.permit
    run = store.get("NIGHT", key) or dict(pk="NIGHT", sk=key, grant=permit.grant)
    if run["grant"] != permit.grant:
        raise Hold("PERMISSION_CHANGED")
    now = desk.now()
    if run.get("state") in ("DONE", "PARTIAL", "FAILED"):
        return run
    if millis(now) < run.get("until", 0) or retry_waiting(store, now, run):
        return dict(state="WAITING", reason=run.get("reason", ""), retry_at=run.get("retry_at", 0))
    run.update(state="RUNNING", owner=uuid4().hex, until=millis(now) + LEASE_MS)
    store.commit(run)
    tally = None
    try:
        permit.check(desk.now())

        def papers():
            return collect(
                store,
                desk.now(),
                purpose=permit.purpose,
                grant=permit.grant,
                revalidate=lambda: _permit_active(store, permit, desk.clock),
            )

        links = {}
        if type(store.settings) is OperationsLedger:
            from pjt03.operations.discovery import collect_releases, discover, finish_batch

            events = discover(desk, day, papers)
            binding = store.get("SETUP", "READY")
            if permit.purpose == "early" and binding.get("discovery_plan"):
                gate = minute(day - timedelta(days=1), early.EDITORIAL.hour, early.EDITORIAL.minute)
                if desk.now() < gate:
                    raise Pause("AWAITING_PRIMARY", millis(gate))
            products, calls, links = collect_releases(desk, day, events)
            if not binding.get("discovery_plan"):
                links = {event.event_id: ["arxiv"] for event in events}
                run["source_outcomes"] = {
                    "arxiv": source_outcomes.papers(len(events), events.source_failure, events.held)
                }
            if permit.purpose == "early" and binding.get("discovery_plan"):
                from pjt03.operations import bulletin_updates, cloud_updates, discovery

                if cloud_updates.scope(binding, day):
                    run.pop("cloud_not_run", None)
                    try:
                        journal = discovery._journal(
                            store, desk.clock, day, permit, binding["discovery_plan"]
                        )
                        notes, senders = cloud_updates.collect(desk, day, journal, metrics=run)
                        links.update({event.event_id: ["cloud_notes"] for event in notes})
                        products.extend(notes)
                        calls.update(senders)
                        run.pop("cloud_failure", None)
                        run["cloud_matched"] = len(notes)
                    except Hold, ValueError, OSError:
                        run["cloud_failure"] = True
                if bulletin_updates.scopes(binding, day):
                    try:
                        journal = discovery._journal(
                            store, desk.clock, day, permit, binding["discovery_plan"]
                        )
                        items, senders, counts = bulletin_updates.collect(
                            desk, day, journal, products, metrics=run
                        )
                        for eid, sender in senders.items():
                            links[eid] = source_links.lookup({}, eid, sender.rights)
                        products.extend(items)
                        calls.update(senders)
                        run.pop("bulletin_failure", None)
                        run["bulletin_matched"] = len(items)
                        run["bulletin_counts"] = counts
                        if -1 in counts.values():
                            run["bulletin_failure"] = True
                    except Hold, ValueError, OSError:
                        run["bulletin_failure"] = True
        else:
            events, products, calls = papers(), [], {}
        release = minute(day, 7)
        recovered = set()
        if permit.purpose == "early":
            previous = store.get("RECOVERY_RUN", (day - timedelta(days=2)).isoformat())
            if previous.get("grant") == permit.grant and previous.get("due") == key:
                recovered.update(previous.get("event_ids", ()))
        received = (*events, *products)
        age = early.intake_age(day) if permit.purpose in ("daily", "early") else early.MAX_AGE
        within_age = [e for e in received if 0 <= millis(release) - e.lead.published_at <= age]
        legacy_ids = set(legacy_article_days(store))
        eligible = {
            e.event_id: e
            for e in within_age
            if e.event_id not in permit.excluded
            and e.event_id not in recovered
            and not is_article_stopped(store, e.event_id)
            and e.event_id not in legacy_ids
            and not store.get("NEWS", e.event_id)
            and retryable(store.get("REVIEW", e.event_id), key)
        }
        count = len(eligible)
        # Selection average is a planning signal. Reservations remain authoritative.
        limits_by_stage = daily_limits(store.settings, day)
        six = policy.NEW_ARTICLE_FORMAT == "six"
        reservations = {
            stage: editorial_route(stage).micros(*limits)
            for stage, limits in limits_by_stage.items()
            if not six or stage != "question"
        }
        # Include the largest eligible initial check and its possible recheck.
        check_cap = limits_by_stage["check"][1]
        if eligible.keys() - calls.keys():
            check_cap = paper_check_cap(store.settings, day)
        if any(getattr(calls.get(eid), "publisher_check", False) for eid in eligible):
            check_cap = max(check_cap, 8192)
        reservations["check"] = editorial_route("check").micros(
            limits_by_stage["check"][0], check_cap
        )
        repair_cost = 0
        if store.settings == OperationsLedger("early"):
            repair_cost = (
                editorial_route("article", repair_phase="repair").micros(
                    REWRITE_INPUT, limits_by_stage["article"][1]
                )
                + reservations["check"]
            )
        existing = desk.rows()
        saved = occupied(existing, key)
        resumed = [r for r in existing if r.get("night_pass", {}).get("day") == key]
        # An interrupted event may still be eligible. Replaying its cache uses
        # its original slot. Budget.reserve enforces the limit atomically.
        started = started_draft_events(store, day, purpose=budget_purpose_for_store(store))
        elsewhere = len(started.difference(eligible))
        limit = desk.review_limit(day)
        budgeted = budgeted_supply(store.settings, day)
        capacity = count if budgeted else max(0, MAX_DRAFT_EVENTS - elsewhere)
        attempts = min(count, capacity) if saved < limit else 0
        slots = min(attempts, max(0, limit - saved))
        # A ceiling for planning only. Calls reserves each actual encoded input.
        extra = 0
        full = sum("document" in getattr(calls.get(e), "rights", {}) for e in eligible)
        if full:
            from pjt03.editorial.paper_pilot import FULLTEXT_INPUT

            for stage, phase, output, prior in [
                ("article", None, limits_by_stage["article"][1], reservations["article"]),
                ("check", None, check_cap, reservations["check"]),
                (
                    "article",
                    "repair",
                    limits_by_stage["article"][1],
                    repair_cost - reservations["check"],
                ),
                ("check", "repair", check_cap, reservations["check"]),
            ]:
                extra += (
                    editorial_route(stage, repair_phase=phase).micros(FULLTEXT_INPUT, output)
                    - prior
                )

        # December pilot: 9 measured selections, 3 drafts and checks, 2 questions.
        select_cost = Fraction(2783, 9) * count

        # Reprice the pilot at today's rates. All these models have a 1:5 token price ratio.
        def estimate(stage, cost, count, original):
            return Fraction(
                cost * editorial_route(stage).input_nano_usd, count * original.input_nano_usd
            )

        article_cost = (
            estimate("article", 64641, 3, NEON)
            + estimate("check", 46094, 3, SOL)
            + (0 if six else estimate("question", 52575, 2, NEON))
        )
        if not run.get("started"):
            run.update(
                received=len(events) + len(products),
                skipped=len(events) + len(products) - count,
                invalid=events.held,
                forecast_micro_usd=round(select_cost + article_cost * slots),
                max_micro_usd=(
                    reservations["select"] * count
                    + min(full, attempts) * extra
                    + (reservations["article"] + reservations["check"] + repair_cost) * attempts
                    + reservations.get("question", 0) * slots
                ),
            )
        if type(store.settings) is OperationsLedger and binding.get("discovery_plan"):
            tally = funnel.Tally(received, within_age, resumed, events)
        if (
            count
            and not run.get("started")
            and permit.limit < select_cost + max(reservations.values())
        ):
            raise Pause("BUDGET_BLOCKED", millis(minute(now.date() + timedelta(days=1), 0)))
        run["started"] = True

        arrivals = {r["sk"]: r["night_pass"].get("origin") for r in resumed}

        arrived_sources = {r["sk"]: r.get("discovery_source_ids") for r in resumed}

        def prepare(event):
            sender = calls.get(event.event_id)
            if sender and "document" in getattr(sender, "rights", {}):
                from pjt03.operations.fulltext import prepare as expand

                event = expand(sender, event)
                eligible[event.event_id] = event
            return event

        def checkpoint(row):
            if millis(desk.now()) >= run["until"]:
                raise Pause("TIME_SLICE")
            event = eligible[row["event_id"]]
            if handler := calls.get(event.event_id):
                handler.validate(event, desk.now())
                release_info = dict(rights=handler.rights, version=event.lead.version)
            else:
                release_info = None
            ids = links.get(event.event_id)
            if not desk.enqueue(
                day, event, row, release=release_info, night=True, initial=True, source_ids=ids
            ):
                return
            arrived_sources[event.event_id] = ids
            arrivals[event.event_id] = supply.origin(release_info)
            if tally:
                tally.drafted.add(row["event_id"])

        paper_calls = Calls(desk, day, night_papers=True)

        checked = set()

        def invoke(event, stage, **fields):
            if stage == "check":
                checked.add(event.event_id)
                if tally:
                    tally.generated.add(event.event_id)
            result = calls.get(event.event_id, paper_calls)(event, stage, **fields)
            if tally and stage == "check":
                tally.checked.add(event.event_id)
            return result

        def capture(event, draft, selection, reason):
            if type(store.settings) is OperationsLedger and event.event_id not in calls:
                quality.save_hold(
                    desk,
                    day,
                    event,
                    draft,
                    selection,
                    reason,
                    repairable=can_repair(store, day, event, paper_calls),
                )

        with owner_window_supply(store, day, phase="initial"):
            rows = edit_events(
                eligible.values(),
                permit.grant,
                release,
                invoke,
                refill=True,
                six=six,
                on_draft=checkpoint,
                prepare=prepare,
                prefer_tied=_product_preference(desk, day, run, calls),
                on_hold=capture,
                product_review=policy_day(day) >= GROUNDED_EDITION,
                uses_detail=lambda event: getattr(
                    calls.get(event.event_id), "detail_premises", False
                ),
                can_repair=lambda event: can_repair(
                    store, day, event, calls.get(event.event_id, paper_calls)
                ),
                draft_limit=limit,
                already=saved,
                started_elsewhere=elsewhere,
                budgeted=budgeted,
                banned=permit.banned,
            )
        if calls and permit.purpose == "early":
            from pjt03.operations.release_edit import save_hold

            for result in rows:
                eid = result["event_id"]
                if "held_article" in result and eid in calls:
                    if millis(desk.now()) >= run["until"]:
                        raise Pause("TIME_SLICE")
                    if not getattr(calls[eid], "short_record", False):
                        save_hold(desk, day, eligible[eid], result, calls[eid])
                    result.pop("held_article")
                    result.pop("held_findings")
            compared = [
                r["repair_comparison"] for r in (*rows, *resumed) if "repair_comparison" in r
            ]
            if compared:
                run["repair_comparison"] = dict(
                    pairs=len(compared),
                    **{
                        name: sum(item[name] for item in compared)
                        for name in ("resolved", "persisting", "added")
                    },
                )
        counts = Counter(DRAFT=saved)
        failures = (
            finish_batch(
                desk, day, rows, {e.event_id for e in received}, {e.event_id for e in within_age}
            )
            if type(store.settings) is OperationsLedger
            else 0
        )
        failures += (
            int(bool(events.source_failure))
            + int(bool(run.get("cloud_failure")))
            + int(bool(run.get("bulletin_failure")))
        )
        for row in rows:
            if millis(desk.now()) >= run["until"]:
                raise Pause("TIME_SLICE")
            desk.check(desk.now())
            event = eligible[row["event_id"]]
            if row["status"] == "EXCLUDED":
                reason = (row.get("selection") or {}).get("reason")
                if not reason:
                    row.update(status="HELD", reason="INVALID_OUTPUT", selection=None)
            counts[row["status"]] += 1
            if row.get("reason") in TECHNICAL or row.get("question_issue") in TECHNICAL:
                failures += 1
            if row["status"] != "DRAFT" and event.event_id not in calls:
                review = store.get("REVIEW", event.event_id) or dict(pk="REVIEW", sk=event.event_id)
                for key_name in (
                    "unsafe_text",
                    "number_check",
                    "check_origin",
                    "auto_repair",
                    "evidence_gap",
                    "premise_check",
                ):
                    review.pop(key_name, None)
                    if key_name in row:
                        review[key_name] = row[key_name]
                review.update(
                    day=key,
                    grant=permit.grant,
                    title=event.lead.title,
                    version=event.lead.version,
                    selection=row.get("selection"),
                    ai_category=event.lead.ai_category,
                    state=row["status"],
                    reason=row["reason"],
                )
                store.commit(review, active_grant=permit.grant)
        from pjt03.daily.followup import save_spares

        save_spares(desk, day, rows, eligible, calls)
        run.update(
            state="PARTIAL" if events.held or failures else "DONE",
            counts=dict(counts),
            pipeline=pipeline.summarize(
                rows, checked, saved - occupied(resumed, key), resumed=resumed
            ),
            related=saved
            + sum(bool(r.get("selection")) and r["status"] != "EXCLUDED" for r in rows),
            held=counts["HELD"],
            technical=failures,
            reason=events.source_failure,
        )
        if type(store.settings) is OperationsLedger:
            run["source_reached"] = source_links.reached(arrived_sources)
        if permit.purpose == "early":
            run["initial_supply"] = supply.freeze(arrivals)
            run["unsafe_counts"] = pipeline.unsafe_counts(rows, checked)
            run["check_error_counts"] = pipeline.check_error_counts(rows, checked)
            run["generation_counts"] = pipeline.generation_counts(rows, checked)
            run["validation_counts"] = pipeline.validation_counts(rows, checked)
    except HarvestError as exc:
        run.pop("retry_at_clock", None)
        run.update(
            state="WAITING" if exc.retry_at and not exc.block else "FAILED",
            retry_at=exc.retry_at,
            reason=exc.reason,
        )
    except Pause as exc:
        run.update(state="WAITING", reason=exc.reason, retry_at=exc.retry_at)
        if exc.real_clock:
            run["retry_at_clock"] = "real"
        else:
            run.pop("retry_at_clock", None)
    route_outcomes.capture(store, run, tally)
    run.update(until=0, finished=millis(desk.now()))
    store.commit(run)
    return run


def _monitor(desk):
    now = desk.now()
    key = now.date().isoformat()
    row = desk.store.get("MONITOR", key)
    if row:
        if row.get("target") != desk.target:
            raise Hold("STORE_CONFLICT")
        return row
    issue = desk.store.get("ISSUE", key)
    check = desk.store.get("WEB_CHECK", key)
    items, _ = desk.listing()
    ids = [item["id"] for item in items if item["date"] == key]
    if issue.get("target") != desk.target:
        issue, ids = {}, []  # Another run published these. They stay readable but do not count.
    if (now.hour, now.minute) != (7, 15):
        reason = "MONITOR_LATE"
    elif not issue:
        reason = "MISSING_ISSUE"
    elif confirmed_at(issue, check) is None:
        reason = check.get("reason") or "WEB_UNCONFIRMED"
    else:
        reason = verify(desk, issue) or ("PARTIAL" if issue["partial"] else "")
    desk.check(desk.now())
    row = dict(
        pk="MONITOR",
        sk=key,
        state="CHECK_REQUIRED" if reason else "OK",
        published=len(ids),
        reason=reason,
        at=millis(now),
        **({"target": desk.target} if desk.target else {}),
    )
    desk.store.commit(row, active_grant=desk.permit.grant)
    return row


def tick(store, clock, permit, *, scheduled_start=None):
    try:
        return _tick(store, clock, permit, scheduled_start=scheduled_start)
    except Conflict:
        return dict(state="CONFLICT")


def _within_slot(now, cur) -> bool:
    if cur.date() != now.date():
        return False
    if time(7) <= now.time() < time(7, 15):
        return cur.time() < time(7, 15)
    return True


def _tick(store, clock, permit, *, scheduled_start=None):
    now = scheduled_start or clock.now().astimezone(JST)
    morning = scheduled_start is not None and permit.purpose == "daily" and 7 <= now.hour < 18
    if (
        type(store.settings) not in (DailyLedger, OperationsLedger)
        or store.settings.purpose != permit.purpose
    ):
        raise Hold("PURPOSE_DENIED")
    if type(store.settings) is OperationsLedger:
        from pjt03.operations.runtime import CloudPermit

        if type(permit) is not CloudPermit or permit.store is not store:
            raise Hold("PURPOSE_DENIED")
    binding = store.get("SETUP", "READY")
    if (
        not binding
        or binding.get("purpose") != permit.purpose
        or binding.get("revoked")
        or binding.get("grant") != permit.grant
    ):
        raise Hold("PERMISSION_CHANGED")
    if closed(now, permit.until):
        if morning:
            return dict(state="EXPIRED")
        binding["revoked"] = True
        store.commit(binding)
        expire(store, now, revoke=True)
        return dict(state="EXPIRED")
    permit.check(now)
    if not morning:
        from pjt03.operations.manual import Run
        from pjt03.reader.contract import ApiError

        run = getattr(store, "run", None)
        try:
            expire(store, now)
        except Conflict:
            # Cleanup runs only in the night job on the split stack.
            if isinstance(run, Run):
                if not _within_slot(now, clock.now().astimezone(JST)):
                    raise
                run.refresh()
            expire(store, clock.now())
        except ApiError as exc:
            if (
                not isinstance(run, Run)
                or exc.code != "UNAVAILABLE"
                or not _within_slot(now, clock.now().astimezone(JST))
            ):
                raise
            run.refresh()
            expire(store, clock.now())
    if permit.purpose == "candidate":
        end = EXTENDED_END if permit.extended else CANDIDATE_END
        if now < CANDIDATE_START or now >= end + timedelta(hours=1) or now.hour < 18 and now < end:
            return dict(state="IDLE")
        collect(
            store,
            now,
            purpose="candidate",
            grant=permit.grant,
            extended=permit.extended,
            revalidate=lambda: _permit_active(store, permit, clock),
        )
        return dict(state="COLLECTED")
    start = DAILY_START if permit.purpose == "daily" else EXTENDED_END + timedelta(days=1)
    if permit.purpose == "daily" and now >= DAILY_START.replace(hour=18) + timedelta(days=14):
        return dict(state="IDLE")
    if permit.purpose == "rehearsal" and now >= DAILY_START.replace(hour=18):
        return dict(state="IDLE")
    if permit.purpose == "early":
        if now < early.FIRST_RUN:
            return dict(state="IDLE")
    elif now < start.replace(hour=18):
        return dict(state="IDLE")
    desk = Desk(store, clock, permit)
    try:
        if now.time() >= early.opening(permit.purpose) or now.time() < time(6, 45):
            day = early.issue_date(now, permit.purpose)
            from pjt03.daily.followup import follow_up

            result = follow_up(desk, day) or recheck(desk, day) or _night(desk, day)
            if type(store.settings) is OperationsLedger:
                from pjt03.operations.discovery import verify_pending

                try:
                    verify_pending(desk, day)
                except Conflict:
                    # The separate board keeps unresolved attempts visible for review.
                    return dict(result, discovery="CONFLICT")
            return result
        if time(7) <= now.time() < time(7, 15):
            from pjt03.operations.manual import Run
            from pjt03.reader.contract import ApiError

            run = getattr(store, "run", None)
            try:
                issue = desk.publish()
            except Conflict:
                # No external calls in publish. Rebuild once from current grants and
                # withdrawals; never commit a subset of the issue or its updates.
                if not _within_slot(now, desk.now()):
                    raise
                if isinstance(run, Run):
                    run.refresh()
                issue = desk.publish()
            except ApiError as exc:
                if (
                    not isinstance(run, Run)
                    or exc.code != "UNAVAILABLE"
                    or not _within_slot(now, desk.now())
                ):
                    raise
                run.refresh()
                issue = desk.publish()
            try:
                check = check_delivery(desk, issue)
            except Conflict:
                if not isinstance(run, Run) or not _within_slot(now, desk.now()):
                    raise
                run.refresh()
                check = check_delivery(desk, issue)
            except ApiError as exc:
                if (
                    not isinstance(run, Run)
                    or exc.code != "UNAVAILABLE"
                    or not _within_slot(now, desk.now())
                ):
                    raise
                run.refresh()
                check = check_delivery(desk, issue)
            state = "PUBLISHED" if issue["ids"] else "NO_PUBLICATION"
            return dict(
                state=state if check["state"] == "OK" else "CHECK_REQUIRED",
                reason=check["reason"],
                published=len(issue["ids"]),
                partial=issue["partial"],
            )
        if time(7, 15) <= now.time():
            return _monitor(desk)
        return dict(state="IDLE")
    except Conflict:
        return dict(state="CONFLICT")
