"""Daily-only model calls. Recheck material and policy before every reservation and send."""

import os
import re
from dataclasses import asdict, replace
from datetime import date, timedelta

from pjt03.adapters import models
from pjt03.adapters.dynamo import Store
from pjt03.collection.feed import normalize
from pjt03.collection.materials import ALLOWED_LIVE_FEED_URL
from pjt03.common.clock import EPOCH, JST, closed, earliest, millis
from pjt03.common.config import DailyLedger, OperationsLedger, digest, encoded
from pjt03.common.rehearsal import SendRefused, policy_day, rehearsal, source_end
from pjt03.daily import early, policy
from pjt03.daily.desk import check_news_version, minute
from pjt03.daily.harvest import DAILY_START, EXTENDED_END
from pjt03.editorial.course_index import hints
from pjt03.editorial.paper_pilot import (
    DAILY_LIMITS,
    FOCUSED_CHECK_EDITION,
    FULLTEXT_INPUT,
    GROUNDED_EDITION,
    PAPER_FOCUS_EDITION,
    REWRITE_INPUT,
    inputs,
    selection_limits,
)
from pjt03.editorial.response import parse_paper_response, parse_response
from pjt03.editorial.selection import LECTURE_HASH, TOPIC_HASH, Hold
from pjt03.run_control.costs import (
    REPAIR_POLICY,
    Budget,
    TerminalHold,
    Usage,
    _strict_iso_date,
    budget_purpose_for_store,
    editorial_route,
    openai_editorial,
    real_now,
    validate_budget_purpose,
)
from pjt03.run_control.model_policy import classify_failure


def _fulltext_size(route, stage, prompt, data, output):
    size = (
        models.request_bytes(
            route, prompt, data, output, stage=stage if openai_editorial() else None
        )
        + 512
    )
    if size > FULLTEXT_INPUT:
        raise Hold("INPUT_TOO_LARGE")
    return size


class Pause(Exception):
    """Stop the entire pass before ranking partially evaluated candidates."""

    def __init__(self, reason, retry_at=0, *, real_clock: bool = False):
        self.retry_at = retry_at
        self.reason = reason
        self.real_clock = real_clock
        super().__init__(reason)


def check_input(event, permit, now):
    story = event.lead
    base = story.version.rsplit("v", 1)[0]
    url = "https://arxiv.org/abs/" + base
    if permit.purpose == "early":
        allowed = (
            story.source.source_id == early.SOURCE_ID
            and story.source.feed_url == early.URL
            and story.source.policy_id == early.POLICY_ID
            and story.version.endswith("v1")
            and story.published_at >= millis(early.START)
            and now >= early.FIRST_RUN
        )
    else:
        allowed = (
            story.source.source_id == "arxiv_cs_cl"
            and story.source.feed_url == ALLOWED_LIVE_FEED_URL
            and story.source.policy_id == f"arxiv-cs-cl-{permit.purpose}-v1"
            and millis(
                DAILY_START if permit.purpose == "daily" else EXTENDED_END + timedelta(days=1)
            )
            <= story.published_at
        )
    if not (
        permit.purpose in ("daily", "rehearsal", "early")
        and event.event_id not in permit.excluded
        and allowed
        and re.fullmatch(r"[0-9]{4}\.[0-9]{5}v[1-9][0-9]*", story.version)
        and story.url == "https://arxiv.org/abs/" + story.version
        and event.event_id == digest(encoded(("source", url)))
        and story.facts
        and digest(normalize("\n".join(story.facts)).encode()) == story.description_hash
        and story.published_at <= millis(now)
        and (
            permit.purpose != "rehearsal"
            or story.published_at < millis(DAILY_START)
            and now < DAILY_START.replace(hour=7)
        )
    ):
        raise Hold("PURPOSE_DENIED")


def daily_limits(settings, day):
    """Keep the reservation and request fingerprint of in-flight editions."""
    if settings == OperationsLedger("early") and policy_day(day) >= GROUNDED_EDITION:
        return {
            **DAILY_LIMITS,
            "select": selection_limits(day, early=True),
            "article": (DAILY_LIMITS["article"][0], 16384),
            "question": (DAILY_LIMITS["question"][0], 8192),
        }
    return DAILY_LIMITS


PAPER_CHECK_EDITION = date(2026, 12, 23)


def paper_check_cap(settings, day):
    if settings == OperationsLedger("early") and policy_day(day) >= PAPER_CHECK_EDITION:
        return 8192
    return DAILY_LIMITS["check"][1]


def _limit_reason(stage, text, usage, cap, *, six=False):
    # Best-effort metadata for atomic settlement. Never skip the post-settlement parser.
    try:
        if not isinstance(usage, Usage) or usage.outputs != cap:
            return ""
        if stage == "select" and not text:
            return "SELECT_OUTPUT_LIMIT"
        if stage == "article":
            parse_paper_response(text, at_limit=True, six=six)
        elif stage == "check":
            parse_response(text, stage)
    except Hold as exc:
        if stage == "article" and exc.reason == "ARTICLE_OUTPUT_LIMIT":
            return exc.reason
        if stage == "check" and exc.reason == "INVALID_OUTPUT":
            return "CHECK_OUTPUT_LIMIT"
    except Exception:
        # The normal validation path below still rejects an unparseable response.
        return ""
    return ""


class Calls:
    def __init__(self, desk, day, *, night_papers=False, budget_purpose: str | None = None):
        if type(desk.store.settings) not in (
            DailyLedger,
            OperationsLedger,
        ) or desk.store.settings.purpose not in (
            "daily",
            "rehearsal",
            "early",
        ):
            raise Hold("PURPOSE_DENIED")
        self.desk = desk
        self.day = day
        self.night_papers = night_papers
        self.budget_purpose = (
            validate_budget_purpose(budget_purpose)
            if budget_purpose is not None
            else budget_purpose_for_store(
                desk.store, development=bool(getattr(self, "development", False))
            )
        )
        if self.budget_purpose == "daily" and type(desk.store) is not Store:
            raise Hold("PURPOSE_DENIED")
        self.start = desk.clock.monotonic()

    def limits(self, stage):
        return daily_limits(self.desk.store.settings, self.day)[stage]

    def validate(self, event, now):
        check_input(event, self.desk.permit, now)

    def request(self, event, stage, fields):
        return inputs(
            event,
            stage,
            daily=True,
            edition=self.day,
            early=self.desk.store.settings == OperationsLedger("early"),
            fulltext="fulltext" in getattr(self, "rights", {}),
            **fields,
        )

    def guard(self, event):
        now = self.desk.now()
        opening = early.opening(self.desk.permit.purpose)
        start = minute(self.day - timedelta(days=1), opening.hour, opening.minute)
        if not start <= now < minute(self.day, 6, 45):
            raise Pause("WINDOW_CLOSED")
        if self.desk.clock.monotonic() - self.start >= 600:
            raise Pause("TIME_SLICE")
        self.desk.check(now)
        self.validate(event, now)
        try:
            self._check_owner_input(event)
        except Hold as exc:
            if exc.reason != "RETRY_BLOCKED":
                raise
            from pjt03.operations.owner_window import window

            raise Pause(
                exc.reason,
                self._retry_at("openai"),
                real_clock=window(self.desk.store) is not None,
            ) from None
        return now

    def _retry_at(self, provider):
        from pjt03.operations.owner_window import window

        store = self.desk.store
        purpose = self._resolved_budget_purpose()
        scopes = (
            (provider, "dev_" + provider)
            if (window(store) is not None or purpose == "dev")
            else (provider,)
        )
        return max(store.get("PROBE_STOP", scope).get("retry_at", 0) for scope in scopes)

    def _resolved_budget_purpose(self) -> str:
        if getattr(self, "development", False):
            return "dev"
        if hasattr(self, "budget_purpose"):
            return self.budget_purpose
        return budget_purpose_for_store(self.desk.store)

    def _real_ends(self, event):
        # The source of a release closes on its simulated morning. Its real end is in its rights.
        if rights := getattr(self, "rights", None):
            return [rights["until"]]
        return [story.source.expires_at for story in event.stories]

    def _check_owner_input(self, event):
        """Recheck in real time what the daily rules only check on the simulated clock."""
        from pjt03.operations.owner_window import window

        store = self.desk.store
        if window(store) is None:
            return
        from pjt03.operations.releases import allowed

        wall = store.run.clock.now()
        rights = getattr(self, "rights", None)
        if rights is not None and not allowed(store.get("SETUP", "READY"), rights, wall):
            raise Hold("PERMISSION_CHANGED")
        if closed(wall, *self._real_ends(event)):
            raise Hold("PERMISSION_CHANGED")
        io = rehearsal.get()
        if io is None or io.store is not store:
            raise Hold("PERMISSION_CHANGED")
        if rights is None:
            self._check_owner_paper(event)
        io.check_send()

    def _check_owner_paper(self, event):
        """Only the exact facts of a saved draft or a live snapshot can be sent."""
        from pjt03.daily.harvest import HarvestError
        from pjt03.daily.inbox import _snapshot

        store = self.desk.store
        if news := store.get("NEWS", event.event_id):
            story = event.lead
            if (
                news["evidence"]["source_version"] != story.version
                or tuple(news["evidence"]["facts"]) != story.facts
            ):
                raise Hold("PERMISSION_CHANGED")
            return
        slot = (self.day - timedelta(days=1)).isoformat()
        run = store.get("INBOX#cs.IR", "RUN#" + slot)
        if not run or run.get("day") != slot or run.get("purpose") != "early":
            raise Hold("PERMISSION_CHANGED")
        try:
            rows = _snapshot(store, run, self.desk.permit.grant)
        except HarvestError, KeyError, TypeError:
            raise Hold("PERMISSION_CHANGED") from None
        for story in event.stories:
            if not any(
                row["event_id"] == event.event_id
                and row["version"] == story.version
                and row["title"] == story.title
                and row["url"] == story.url
                and row["published_at"] == story.published_at
                and tuple(row["facts"]) == story.facts
                for row in rows
            ):
                raise Hold("PERMISSION_CHANGED")

    def fingerprint(
        self,
        event,
        stage,
        limits,
        prompt,
        data,
        repair_phase=None,
        rewrite_version=None,
        *,
        route=None,
    ):
        return digest(
            encoded(
                [
                    self.day.isoformat(),
                    self.desk.permit.grant,
                    event.event_id,
                    stage,
                    LECTURE_HASH if policy.NEW_ARTICLE_FORMAT == "six" else TOPIC_HASH,
                    asdict(
                        route
                        or editorial_route(
                            stage, repair_phase=repair_phase, rewrite_version=rewrite_version
                        )
                    ),
                    limits,
                    digest(prompt.encode()),
                    digest(data),
                    *([REPAIR_POLICY, repair_phase] if repair_phase else []),
                    *(["rewrite", rewrite_version] if rewrite_version is not None else []),
                ]
            )
        )

    def cached(self, stage, phase, fingerprint, limits, *, paper, require_live, six=False):
        cached = self.desk.store.get("CACHE", fingerprint)
        if not cached:
            return None
        if require_live and cached.get("expires_at", 0) * 1000 <= millis(self.desk.now()):
            raise Hold("RECOVERY_UNAVAILABLE")
        if digest(cached["text"].encode()) != cached["hash"]:
            raise Hold("REVISION_MISMATCH")
        if paper:
            return parse_paper_response(cached["text"], six=six)
        return parse_response(cached["text"], stage)

    def __call__(self, event, stage, **fields):
        # Carry only this event's limits through credential, reservation and wire checks.
        io = rehearsal.get()
        if io is None:
            return self._call(event, stage, **fields)
        # This only narrows the deadline. It cannot renew the separate news permission.
        retained = source_end(event.event_id)
        end = earliest(
            *self._real_ends(event),
            None if retained is None else retained * 1000,
        )
        if end is None:
            return self._call(event, stage, **fields)
        token = rehearsal.set(replace(io, source_until=EPOCH + timedelta(milliseconds=end)))
        try:
            return self._call(event, stage, **fields)
        finally:
            rehearsal.reset(token)

    def _call(
        self,
        event,
        stage,
        *,
        review_version=None,
        release_lease=None,
        correction_version=None,
        rewrite_version=None,
        repair_phase=None,
        **fields,
    ):
        desk = self.desk
        store = desk.store
        permit = desk.permit
        desk.check(desk.now())
        self.validate(event, desk.now())
        route = editorial_route(
            stage,
            repair_phase=repair_phase,
            rewrite_version=rewrite_version,
            correction_version=correction_version,
        )
        limits = self.limits(stage)
        if repair_phase is not None and (
            store.settings != OperationsLedger("early")
            or repair_phase not in ("initial", "repair")
            or stage not in ("article", "check", "question")
            or review_version is not None
            or rewrite_version is not None
        ):
            raise Hold("PURPOSE_DENIED")
        daily_paper = (
            self.night_papers
            and stage in ("article", "check")
            and store.settings == OperationsLedger("early")
            and policy_day(self.day) >= PAPER_CHECK_EDITION
        )
        if stage == "check" and getattr(self, "publisher_check", False):
            limits = (limits[0], 8192)
        elif stage == "check" and daily_paper:
            limits = (limits[0], paper_check_cap(store.settings, self.day))
        if ("repair_request" in fields) != (repair_phase == "repair" and stage == "article"):
            raise Hold("PURPOSE_DENIED")
        generation = correction_version is not None
        if (
            generation != ("correction" in fields)
            or generation
            and (
                release_lease is None
                or review_version is not None
                or stage != "article"
                or repair_phase is not None
                or rewrite_version is not None
                or store.settings != OperationsLedger("early")
                or not getattr(self, "rights", None)
                or set(fields) != {"correction", "selection"}
            )
        ):
            raise Hold("PURPOSE_DENIED")
        if "course_matches" in fields:
            raise Hold("PURPOSE_DENIED")
        matches = []
        if (
            stage == "select"
            and "topics" in fields
            and type(store.settings) is OperationsLedger
            and permit.purpose in ("daily", "early")
        ):
            matches = hints(event, stage, route.provider, desk.now())
            if matches:
                fields["course_matches"] = matches
        try:
            if generation:
                from pjt03.operations.correction_worker import model_input

                prompt, data = model_input(self, event, fields)
                limits = REWRITE_INPUT, limits[1]
            else:
                prompt, data = self.request(event, stage, fields)
        except Hold as exc:
            if generation or exc.reason != "INPUT_TOO_LARGE" or not matches:
                raise
            fields.pop("course_matches")
            matches = []
            prompt, data = self.request(event, stage, fields)
        if (rewrite_version is not None or repair_phase == "repair") and stage == "article":
            limits = REWRITE_INPUT, limits[1]
        fulltext = "fulltext" in getattr(self, "rights", {})
        if fulltext:
            limits = _fulltext_size(route, stage, prompt, data, limits[1]), limits[1]
        fingerprint = self.fingerprint(
            event, stage, limits, prompt, data, repair_phase, rewrite_version, route=route
        )
        cache_until = earliest(permit.until, millis(minute(self.day, 7, 15))) // 1000
        if release_lease is not None:
            from pjt03.operations.release_edit import validate_request

            if not generation and (
                stage != "check" or review_version is None or rewrite_version is not None
            ):
                raise Hold("PURPOSE_DENIED")
            version = correction_version if generation else review_version
            cache_until = min(
                cache_until,
                validate_request(
                    desk, self.day, event.event_id, version, release_lease, generation=generation
                ),
            )
            fingerprint = digest(
                encoded(
                    ["release_generation" if generation else "release_review", version, fingerprint]
                )
            )
        paper = (
            stage == "article"
            and policy_day(self.day) >= PAPER_FOCUS_EDITION
            and (not event.routes or "arxiv" in event.routes)
        )
        six = fields.get("six", False)
        cached = self.cached(
            stage,
            repair_phase,
            fingerprint,
            limits,
            paper=paper,
            six=six,
            require_live=bool(
                repair_phase or release_lease is not None or rewrite_version is not None
            ),
        )
        if cached is not None:
            return cached
        from pjt03.operations.owner_window import window

        is_window = window(store) is not None
        if type(store.settings) is OperationsLedger:
            from pjt03.operations.runtime import credential

            try:
                key = credential(route.provider)
            except Hold as exc:
                if exc.reason != "RETRY_BLOCKED":
                    raise
                raise Pause(
                    exc.reason, self._retry_at(route.provider), real_clock=is_window
                ) from None
        else:
            key = os.environ.get(
                {"openai": "PJT03_OPENAI_KEY", "google": "PJT03_GEMINI_KEY"}[route.provider]
            )
        if not key:
            raise Pause("MISSING_KEY")
        budget = Budget(store, permit.limit, *limits)
        now = self.guard(event)
        window_shared = False
        if type(store.settings) is OperationsLedger and is_window:
            marker = getattr(getattr(store, "run", None), "marker", None)
            window_shared = isinstance(marker, dict) and marker.get("shared_daily") is True
        purpose = self._resolved_budget_purpose()
        try:
            ticket = budget.reserve(
                self.day,
                now,
                event.event_id,
                stage,
                fingerprint,
                simulated=False,
                route=route,
                review_version=review_version,
                correction_version=correction_version,
                rewrite_version=rewrite_version,
                repair_phase=repair_phase,
                budget_purpose=purpose,
            )
        except Hold as exc:
            if isinstance(exc, TerminalHold):
                raise
            if exc.reason == "RESERVATION_DAY_CHANGED":
                raise Pause(exc.reason) from None
            if exc.reason == "BUDGET_BLOCKED":
                real_day_dt = real_now(store, now).astimezone(JST)
                raise Pause(
                    exc.reason,
                    millis(minute(real_day_dt.date() + timedelta(days=1), 0)),
                    real_clock=is_window,
                ) from None
            if exc.reason in ("RETRY_BLOCKED", "RESERVATION_CONFLICT"):
                raise Pause(
                    exc.reason, self._retry_at(route.provider), real_clock=is_window
                ) from None
            raise
        if (
            window_shared
            and purpose == "manual"
            and not budget.is_fresh_reservation(
                ticket, self.day, event.event_id, stage, fingerprint
            )
        ):
            raise TerminalHold("OUTCOME_UNKNOWN")
        try:
            at = self.guard(event)
            if matches and hints(event, stage, route.provider, at) != matches:
                raise Hold("PERMISSION_CHANGED")
            if repair_phase and store.get("NEWS", event.event_id):
                raise Hold("REVISION_MISMATCH")
            if rewrite_version is not None:
                current = store.get("NEWS", event.event_id)
                check_news_version(store, current)
                if (
                    current.get("state") != "REWRITE"
                    or current.get("rewrite_version") != rewrite_version
                    or current.get("grant") != permit.grant
                    or millis(at) >= current.get("review_until", 0) * 1000
                ):
                    raise Hold("REVISION_MISMATCH")
            if release_lease is not None:
                validate_request(
                    desk, self.day, event.event_id, version, release_lease, generation=generation
                )
            elif review_version is not None:
                current = store.get("NEWS", event.event_id)
                check_news_version(store, current)
                if (
                    current.get("review_version") != review_version
                    or current.get("state") != "RECHECK"
                ):
                    raise Hold("REVISION_MISMATCH")
            if fulltext:
                attempt = store.get(ticket.pk, ticket.sk)
                if (
                    attempt.get("status") != "RESERVED"
                    or attempt.get("request_hash") != fingerprint
                    or attempt.get("reserved_micro_usd") != route.micros(*limits)
                    or limits[0] != _fulltext_size(route, stage, prompt, data, limits[1])
                ):
                    raise Hold("RESERVATION_CONFLICT")
                self.validate(event, desk.now())
        except (Hold, Pause) as exc:
            budget.settle(ticket, desk.now(), "CANCELLED", reason=exc.reason)
            if window_shared and isinstance(exc, Pause) and exc.reason == "RETRY_BLOCKED":
                raise Hold(exc.reason) from None
            raise
        attempt_row = store.get(ticket.pk, ticket.sk) or {}
        real_day = real_now(store, at).astimezone(JST).date().isoformat()
        reserved_d = _strict_iso_date(attempt_row.get("cost_day"))
        observed_d = _strict_iso_date(real_day)
        if observed_d < reserved_d:
            budget.settle(ticket, desk.now(), "CANCELLED", reason="RESERVATION_DAY_CHANGED")
            raise TerminalHold("RESERVATION_DAY_CHANGED")
        if observed_d > reserved_d:
            if window_shared and purpose == "manual":
                resumable = budget.cancel_day_rollover(
                    ticket,
                    desk.now(),
                    day=self.day,
                    event_id=event.event_id,
                    stage=stage,
                    request_hash=fingerprint,
                    observed_real_day=real_day,
                )
                if resumable:
                    raise Pause("RESERVATION_DAY_CHANGED")
                raise TerminalHold("RETRY_BLOCKED")
            budget.settle(ticket, desk.now(), "CANCELLED", reason="RESERVATION_DAY_CHANGED")
            raise Pause("RESERVATION_DAY_CHANGED")
        if at.date() != now.date():
            budget.settle(ticket, desk.now(), "CANCELLED", reason="RESERVATION_DAY_CHANGED")
            if at.date() < now.date():
                raise TerminalHold("RESERVATION_DAY_CHANGED")
            raise Pause("RESERVATION_DAY_CHANGED")
        if window_shared and purpose == "manual":
            budget.consume_fresh_reservation(ticket, self.day, event.event_id, stage, fingerprint)
        sent = False
        try:
            wire = {"stage": stage} if openai_editorial() else {}
            if stage == "select" and "topics" in fields and route.provider == "openai":
                wire["legacy_selection"] = True
            reply = models.send_once(route, prompt, data, limits[1], api_key=key, **wire)
            sent = True
            text, usage = models.decode_reply(route, reply)
        except Exception as exc:
            if window_shared and not sent and isinstance(exc, SendRefused):
                budget.settle(ticket, desk.now(), "CANCELLED", reason=exc.reason)
                raise
            budget.settle(ticket, desk.now(), "UNKNOWN", reason="OUTCOME_UNKNOWN")
            raise Hold("OUTCOME_UNKNOWN") from None
        at = desk.now()
        if reply.status != 200:
            decision = classify_failure(
                route.provider, reply.status, reply.code, reply.retry_after, real_now(store, at)
            )
            budget.settle(
                ticket,
                at,
                decision.outcome,
                reason=decision.reason,
                stop_route=decision.stop,
                retry_at=decision.retry_at,
                bad_request=reply.bad_request(),
            )
            if (
                decision.outcome == "TEMPORARY_FAILURE"
                and ticket.number < 3
                and repair_phase != "repair"
            ):
                raise Pause(decision.reason, decision.retry_at, real_clock=is_window)
            raise Hold(decision.reason)
        out = digest(text.encode("utf-8", "surrogatepass")) if text else ""
        track_limit = (
            daily_paper
            or stage == "select"
            or (
                stage in ("article", "check")
                and store.settings == OperationsLedger("early")
                and policy_day(self.day) >= FOCUSED_CHECK_EDITION
            )
        )
        limit_reason = _limit_reason(stage, text, usage, limits[1], six=six) if track_limit else ""
        try:
            cost = budget.settle(
                ticket, at, "DONE", usage=usage, output_hash=out, reason=limit_reason
            )
        except Hold as exc:
            if exc.reason == "USAGE_UNKNOWN":
                budget.settle(ticket, at, "UNKNOWN", reason=exc.reason)
            raise
        if cost > route.micros(*limits):
            raise Hold("COST_OVERRUN")
        desk.check(at)
        self.validate(event, at)
        if limit_reason:
            raise Hold(limit_reason)
        if (
            stage == "article"
            and (getattr(self, "short_record", False) or fields.get("record_brief") is True)
            and not text
            and usage.visible == 0
            and usage.thinking == limits[1]
        ):
            raise Hold("ARTICLE_OUTPUT_LIMIT")
        if stage == "question" and not text and usage.visible == 0 and usage.thinking >= limits[1]:
            raise Hold("QUESTION_OUTPUT_LIMIT")
        result = (
            parse_paper_response(text, at_limit=usage.outputs == limits[1], six=six)
            if paper
            else parse_response(text, stage)
        )
        if stage == "article" and fields.get("treatment") is not None:
            from pjt03.editorial.bulletin_policy import article_output

            # The attempt hashes the provider response. Cache only the validated draft,
            # with its own checksum. Never propagate verbatim evidence to the next stage.
            result = article_output(result, fields["treatment"], event, six=six)
            text = encoded(result).decode("utf-8")
        if millis(at) < millis(minute(self.day, 7, 15)):
            end = source_end(event.event_id)
            store.commit(
                dict(
                    pk="CACHE",
                    sk=fingerprint,
                    hash=digest(text.encode()),
                    text=text,
                    expires_at=cache_until,
                    **({"retention_until": end} if end is not None else {}),
                ),
                active_grant=permit.grant,
            )
        return result
