"""One request per delivery language, with a bounded number of search actions. No raw results or keys in the ledger."""

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta

from pjt03.adapters import models
from pjt03.adapters.dynamo import Conflict, Store
from pjt03.common.clock import JST, Clock, closed, ends_within, millis
from pjt03.common.config import Hold, OperationsLedger, digest, encoded
from pjt03.daily import early
from pjt03.daily.desk import minute
from pjt03.daily.harvest import DAILY_START
from pjt03.run_control.allocations import (
    effective_limit,
    extend_share,
    has_legacy_daily_probe_day,
    provider_limit,
    reserve_share,
    row_budget_purpose,
    settle_share,
    settlement_total_pk,
    validate_budget_purpose,
)
from pjt03.run_control.costs import ROUTES, TerminalHold, check_provider_totals
from pjt03.run_control.model_policy import Decision, classify_failure

from .parsers import citations
from .primary import early_window
from .types import Hit, Invalid

ROUTE = ROUTES["select"]
TOOL_MICROS = 10_000
OUTPUT_LIMIT = 8192
# The grant covers the maximum reserved exposure. Request fewer actions so
# a small excess in reported calls stays inside that unchanged authorization.
MAX_SEARCH_ACTIONS = 25
REQUESTED_ACTIONS = 20
LEGACY_CAP = 10
LEGACY_REQUEST = 8
QUERIES = {
    "ja": "過去24時間の生成AIモデルの更新、開発ツール、企業導入の発表を探し、発表元への引用リンクを添えてください。",
    "en": "Find AI model updates, developer tools and enterprise deployments announced in the last 24 hours. Cite the original announcements.",
}


@dataclass(frozen=True)
class SearchPolicy:
    """Operator attests the worst-case billed input, including retrieved content."""

    max_inputs: int
    until: int
    bounds_verified: bool = False

    @property
    def fingerprint(self):
        return self._fingerprint(MAX_SEARCH_ACTIONS)

    @property
    def legacy_fingerprint(self):
        return self._fingerprint(LEGACY_CAP)

    def authorized_limits(self, fingerprint):
        # Never silently widen a grant issued for the previous upper bound.
        if fingerprint == self.fingerprint:
            return REQUESTED_ACTIONS, MAX_SEARCH_ACTIONS
        if fingerprint == self.legacy_fingerprint:
            return LEGACY_REQUEST, LEGACY_CAP
        return None

    def _fingerprint(self, cap):
        return digest(
            encoded(
                [
                    asdict(self),
                    asdict(ROUTE),
                    QUERIES,
                    TOOL_MICROS,
                    OUTPUT_LIMIT,
                    cap,
                ]
            )
        )


def search_body(query, *, requested=REQUESTED_ACTIONS):
    return dict(
        model=ROUTE.model,
        input=query,
        tools=[{"type": "web_search"}],
        max_tool_calls=requested,
        parallel_tool_calls=False,
        tool_choice="required",
        reasoning={"effort": ROUTE.effort},
        max_output_tokens=OUTPUT_LIMIT,
        store=False,
        prompt_cache_options={"mode": "explicit"},
    )


def send_search(body: dict, key: str) -> models.WireReply:
    """Reuse the pinned Responses transport with its timeout and no automatic retries."""
    headers = {
        "Content-Type": "application/json",
        "Accept-Encoding": "identity",
        "Authorization": f"Bearer {key}",
    }
    return models._send_http(ROUTE, headers, encoded(body), None, diagnose=True)


_INCOMPLETE_REASONS = {
    "max_output_tokens": "INCOMPLETE_MAX_OUTPUT_TOKENS",
    "content_filter": "INCOMPLETE_CONTENT_FILTER",
    "max_tool_calls": "INCOMPLETE_MAX_TOOL_CALLS",
}


@dataclass(frozen=True)
class Recovered:
    """Only validated citation metadata may leave an unsettled search."""

    items: tuple[Hit, ...]
    reason: str = "CALL_INCOMPLETE"


_ACTIONS = ("search", "open_page", "find_in_page")
_STATUSES = ("completed", "failed", "in_progress", "searching", "incomplete", "ignored")


def _actions(output):
    counts = {}
    for item in output:
        if not isinstance(item, dict) or item.get("type") != "web_search_call":
            continue
        action = item.get("action")
        kind = action.get("type") if isinstance(action, dict) else None
        status = item.get("status")
        bucket = counts.setdefault(kind if kind in _ACTIONS else "other", {})
        key = status if status in _STATUSES else ("missing" if status is None else "other")
        bucket[key] = bucket.get(key, 0) + 1
    return counts


def _diagnostics(reply):
    """Private, bounded observations only. Never use them to release a reservation."""
    if reply.status == 0:
        if reply.code in ("TIMEOUT", "REPLY_TOO_LARGE", "REPLY_TRUNCATED", "INVALID_JSON"):
            return {"transport": reply.code}
        return {"transport": "UNCONFIRMED"}
    if reply.status != 200:
        return {}
    body = reply.body
    if not isinstance(body, dict):
        return {"response": "INVALID_SHAPE"}
    if not body:
        return {"response": "EMPTY"}
    output = body.get("output")
    info = {"response": "RECEIVED", "usage_present": isinstance(body.get("usage"), dict)}
    if isinstance(output, list):
        info["actions"] = _actions(output)
        info["tool_calls"] = sum(sum(v.values()) for v in info["actions"].values())
    return info


def _unknown(reason):
    return Decision("UNKNOWN", reason), None, 0


def _incomplete_reason(body):
    details = body.get("incomplete_details")
    if details is not None:
        reason = details.get("reason") if isinstance(details, dict) else None
        return (
            _INCOMPLETE_REASONS.get(reason, "RESPONSE_INCOMPLETE")
            if isinstance(reason, str)
            else "RESPONSE_INCOMPLETE"
        )
    if body.get("error") is not None:
        return "RESPONSE_ERROR"
    if body.get("status") != "completed":
        return "RESPONSE_INCOMPLETE"
    return None


def _validate_actions(output, cap):
    calls = searches = 0
    unfinished = False
    for item in output:
        kind = item.get("type")
        if kind == "web_search_call":
            action = item.get("action")
            action_type = action.get("type") if isinstance(action, dict) else None
            if item.get("status") != "completed":
                unfinished = True
                if action is not None and action_type not in _ACTIONS:
                    return "ACTION_MISMATCH", 0
                continue
            if action_type not in _ACTIONS:
                return "ACTION_MISMATCH", 0
            calls += 1
            searches += action_type == "search"
        elif kind in ("message", "reasoning"):
            if item.get("status") not in (None, "completed"):
                return "RESPONSE_INCOMPLETE", 0
        else:
            return "UNEXPECTED_OUTPUT", 0
    # Only search carries a search fee. Every action counts towards the tool cap.
    if unfinished:
        # Check the total including unfinished calls before extracting any citations.
        return "CALL_INCOMPLETE", searches
    if calls > cap:
        return "COST_OVERRUN", searches
    return (None, searches) if searches else ("NO_SEARCH", 0)


def _outcome(reply, at, cap):
    if reply.status != 200:
        if reply.status == 429 and reply.code == "credit_balance_exhausted":
            return Decision("STOPPED", "BILLING_BLOCKED", stop=True), None, 0
        return classify_failure("openai", reply.status, reply.code, reply.retry_after, at), None, 0
    body = reply.body
    if not isinstance(body, dict):
        return _unknown("OUTPUT_SHAPE")
    if not body:
        return _unknown("EMPTY_RESPONSE_UNKNOWN")
    incomplete = _incomplete_reason(body)
    if incomplete:
        return _unknown(incomplete)
    if (
        not isinstance(body.get("model"), str)
        or not body["model"]
        or not models._valid_model(ROUTE, body)
    ):
        return _unknown("MODEL_MISMATCH")
    output = body.get("output")
    if not isinstance(output, list) or not all(isinstance(item, dict) for item in output):
        return _unknown("OUTPUT_SHAPE")
    _, usage = models.decode_reply(ROUTE, reply)
    if not usage:
        return _unknown("USAGE_INVALID")
    if usage.cache_read or usage.cache_write:
        return _unknown("CACHE_USAGE")
    issue, count = _validate_actions(output, cap)
    if issue == "CALL_INCOMPLETE":
        return Decision("UNKNOWN", issue), usage, count
    if issue == "COST_OVERRUN":
        return Decision("CHARGED_FAILURE", issue, stop=True), usage, count
    if issue:
        return _unknown(issue)
    return Decision("DONE", ""), usage, count


def _recover(output):
    hits = {}
    for item in output:
        if (
            item.get("type") != "message"
            or item.get("role") != "assistant"
            or item.get("status") != "completed"
        ):
            continue
        try:
            for hit in citations({"output": [item]}):
                hits.setdefault(hit.url, hit)
        except Invalid:
            continue
    return Recovered(tuple(hits.values())) if hits else None


def check_access(store, day, now, grant, *, denied="PURPOSE_DENIED"):
    """One gate for the paid search and public list readers, including rechecks."""
    settings = store.settings
    if (
        type(settings) is not OperationsLedger
        or settings.purpose not in ("early", "daily")
        or store.table != OperationsLedger.table
        or not grant
    ):
        raise Hold(denied)
    purpose = settings.purpose
    if purpose == "early":
        if not early_window(now) or day != early.issue_date(now, purpose):
            raise Hold("WINDOW_CLOSED")
    elif not (
        DAILY_START <= now < DAILY_START + timedelta(days=14, hours=18)
        and day > DAILY_START.date()
        and minute(day - timedelta(days=1), 18) <= now < minute(day, 6, 45)
    ):
        raise Hold("WINDOW_CLOSED")
    binding = store.get("SETUP", "READY")
    if (
        binding.get("purpose") != purpose
        or binding.get("grant") != grant
        or "paused" in binding
        or "revoked" in binding
        or closed(now, binding.get("until", 0))
    ):
        raise Hold("PERMISSION_CHANGED")
    if purpose == "early":
        plan = binding.get("discovery_plan")
        if (
            type(plan) is not dict
            or plan.get("metadata") is not True
            or type(plan.get("routes")) is not list
            or not plan["routes"]
            or not ends_within(plan.get("until", 0), binding["until"])
            or closed(now, plan["until"])
        ):
            raise Hold("PERMISSION_CHANGED")
    return binding


@dataclass(frozen=True)
class Search:
    store: Store
    clock: Clock
    day: date
    grant: str
    limit_micro_usd: int
    key: Callable[[], str] = field(repr=False)
    policy: SearchPolicy | None = None
    send: Callable[[dict, str], models.WireReply] = field(default=send_search, repr=False)
    budget_purpose: str | None = None

    def _check(self, *, reservation=None):
        from pjt03.operations.owner_window import window

        if window(self.store) is not None:
            raise Hold("PERMISSION_DENIED")
        policy = self.policy
        if type(policy) is not SearchPolicy or policy.bounds_verified is not True:
            raise Hold("PERMISSION_DENIED")
        now = self.clock.now().astimezone(JST)
        binding = check_access(self.store, self.day, now, self.grant, denied="PERMISSION_DENIED")
        is_early = binding["purpose"] == "early"
        # The early ledger also funds Gemini. OpenAI still has its own lower cap.
        if (
            type(self.limit_micro_usd) is not int
            or not 0 < self.limit_micro_usd <= (4_000_000 if is_early else 3_000_000)
            or type(policy.max_inputs) is not int
            or policy.max_inputs <= 0
        ):
            raise Hold("BUDGET_BLOCKED")
        limits = policy.authorized_limits(binding.get("web_search"))
        if (
            binding.get("limit") != self.limit_micro_usd
            or type(policy.until) is not int
            or millis(now) >= policy.until
            or not limits
            or (
                reservation
                and limits != (reservation["requested_actions"], reservation["action_cap"])
            )
        ):
            raise Hold("PERMISSION_CHANGED")
        if is_early:
            plan = binding["discovery_plan"]
            if (
                "web_search" not in plan["routes"]
                or plan.get("search_bounds_verified") is not True
                or policy.until != plan["until"]
            ):
                raise Hold("PERMISSION_CHANGED")
        return now, limits, binding

    def _stops(self, now, development):
        rows = []
        for key in ("openai", "dev_web_search" if development else "web_search"):
            stop = self.store.get("PROBE_STOP", key) or dict(pk="PROBE_STOP", sk=key)
            if stop.get("stopped") or stop.get("retry_at", 0) > millis(now):
                raise Hold("ROUTE_BLOCKED")
            rows.append(stop)
        return rows

    def _reserve(self, sk, query, *, budget_purpose: str | None = None):
        now, (requested, cap), binding = self._check()
        purpose = self.budget_purpose if budget_purpose is None else budget_purpose
        purpose = validate_budget_purpose(purpose)
        if purpose not in ("daily", "dev"):
            raise Hold("PURPOSE_DENIED")
        if purpose == "daily" and type(self.store) is not Store:
            raise Hold("PURPOSE_DENIED")
        development = purpose == "dev"
        body = search_body(query, requested=requested)
        pk = "PROBE#" + self.day.isoformat()
        old = self.store.get(pk, sk)
        if old:
            raise Hold("ALREADY_SETTLED" if old["status"] == "SETTLED" else "OUTCOME_UNKNOWN")
        cost_day = now.date().isoformat()
        if has_legacy_daily_probe_day(self.store, cost_day):
            raise Hold("BUDGET_BLOCKED")
        stops = self._stops(now, development)
        total_pk = "PROBE_DAY#" + cost_day
        total = self.store.get(total_pk, "TOTAL") or dict(
            pk=total_pk,
            sk="TOTAL",
            spent_micro_usd=0,
            reserved_micro_usd=0,
            limit_micro_usd=self.limit_micro_usd,
        )
        amount = cap * TOOL_MICROS + ROUTE.micros(self.policy.max_inputs, OUTPUT_LIMIT)
        ceiling = effective_limit(self.limit_micro_usd, day=cost_day)
        if (
            total["limit_micro_usd"] != self.limit_micro_usd
            or total["spent_micro_usd"] + total["reserved_micro_usd"] + amount > ceiling
        ):
            raise Hold("BUDGET_BLOCKED")
        check_provider_totals(total)
        account = total.setdefault("providers", {}).setdefault("openai", dict(reserved=0, spent=0))
        if account["spent"] + account["reserved"] + amount > provider_limit(
            total, "openai", day=cost_day
        ):
            raise Hold("BUDGET_BLOCKED")
        reserve_share(total, "openai", amount, purpose=purpose, day=cost_day)
        account["reserved"] += amount
        total["reserved_micro_usd"] += amount
        row = dict(
            pk=pk,
            sk=sk,
            stage="web_search",
            requested_actions=body["max_tool_calls"],
            action_cap=cap,
            budget_purpose=purpose,
            development=development,
            event_id=digest(encoded([pk, sk])),
            route=asdict(ROUTE),
            cost_day=cost_day,
            reserved_at=millis(now),
            request_hash=digest(
                encoded(
                    [self.store.settings.purpose, pk, sk, self.grant, binding["web_search"], body]
                )
            ),
            reserved_micro_usd=amount,
            status="RESERVED",
            simulated=False,
        )
        self.store.commit(
            row, total, *stops, active_grant=self.grant, setup_revision=binding["revision"]
        )
        return row, body

    def _hold_overrun(self, row, usage):
        """Do not pretend a failed call was billed. Cover the potential cost and stop."""
        calls = row["diagnostics"]["tool_calls"]
        ceiling = max(calls, row["action_cap"]) * TOOL_MICROS + ROUTE.micros(
            max(self.policy.max_inputs, usage.inputs if usage else 0),
            max(OUTPUT_LIMIT, usage.outputs if usage else 0),
        )
        total = self.store.get(settlement_total_pk(self.store, row), "TOTAL")
        if not total:
            raise Hold("BUDGET_BLOCKED")
        extra = ceiling - row["reserved_micro_usd"]
        extend_share(total, "openai", extra, row=row)
        total["reserved_micro_usd"] += extra
        total["providers"]["openai"]["reserved"] += extra
        row.update(reason="COST_OVERRUN", reserved_micro_usd=ceiling)
        is_dev = row_budget_purpose(row) == "dev"
        stop = self.store.get("PROBE_STOP", "dev_web_search" if is_dev else "web_search")
        stop.update(stopped=True, reason=row["reason"], stopped_at=row["finished_at"])
        self.store.commit(row, total, stop)

    def _settle(self, row, result, usage=None, count=0):
        row.update(reason=result.reason, finished_at=millis(self.clock.now()))
        if result.outcome == "UNKNOWN":
            row.update(status="UNKNOWN")
            if row.get("diagnostics", {}).get("tool_calls", 0) > row["action_cap"] or (
                usage and (usage.inputs > self.policy.max_inputs or usage.outputs > OUTPUT_LIMIT)
            ):
                self._hold_overrun(row, usage)
                return
            self.store.commit(row)
            return
        total = self.store.get(settlement_total_pk(self.store, row), "TOTAL")
        if (
            not total
            or total.get("reserved_micro_usd", -1) < row["reserved_micro_usd"]
            or (
                "providers" in total
                and total["providers"].get("openai", {}).get("reserved", -1)
                < row["reserved_micro_usd"]
            )
        ):
            raise Hold("BUDGET_BLOCKED")
        actual = 0
        if usage:
            actual = ROUTE.micros(usage.inputs, usage.outputs) + count * TOOL_MICROS
            row.update(usage=asdict(usage), search_actions=count)
        if "providers" in total:
            settle_share(total, row, "openai", actual)
            account = total["providers"]["openai"]
            account["reserved"] -= row["reserved_micro_usd"]
            account["spent"] += actual
        total["reserved_micro_usd"] -= row["reserved_micro_usd"]
        total["spent_micro_usd"] += actual
        row.update(status="SETTLED", outcome=result.outcome, actual_micro_usd=actual)
        changes = [row, total]
        if (
            count > row["action_cap"]
            or actual > row["reserved_micro_usd"]
            or (usage and (usage.inputs > self.policy.max_inputs or usage.outputs > OUTPUT_LIMIT))
        ):
            row.update(reason="COST_OVERRUN", outcome="CHARGED_FAILURE")
        if result.stop or result.retry_at or row["reason"] == "COST_OVERRUN":
            # Keep genuine authorization and billing failures account-wide.
            is_dev = row_budget_purpose(row) == "dev"
            scope = (
                "openai"
                if result.reason in ("AUTH_BLOCKED", "BILLING_BLOCKED")
                else ("dev_web_search" if is_dev else "web_search")
            )
            stop = self.store.get("PROBE_STOP", scope)
            if result.stop or row["reason"] == "COST_OVERRUN":
                stop.update(stopped=True, reason=row["reason"], stopped_at=row["finished_at"])
            else:
                stop["retry_at"] = max(result.retry_at, stop.get("retry_at", 0))
            changes.append(stop)
        self.store.commit(*changes)

    def __call__(self, language: str) -> dict | Recovered:
        if type(language) is not str or language not in QUERIES:
            raise Hold("ROUTE_DENIED")
        return self._request("TRY#WEB#" + language, QUERIES[language])

    def _request(self, sk, query, *, guard=None, budget_purpose: str | None = None):
        """Shared reservation and single send for fixed, locally defined requests."""
        if guard:
            guard()
        try:
            row, body = self._reserve(sk, query, budget_purpose=budget_purpose)
        except Conflict:
            raise Hold("RESERVATION_CONFLICT") from None
        try:
            key = self.key()
            if not isinstance(key, str) or not key or any(not 33 <= ord(c) <= 126 for c in key):
                raise ValueError
        except Exception:
            self._settle(row, Decision("CANCELLED", "MISSING_KEY"))
            raise Hold("MISSING_KEY") from None
        try:
            if guard:
                guard()
            now, _, _ = self._check(reservation=row)
            reserved_d = date.fromisoformat(row["cost_day"])
            observed_d = now.date()
            if observed_d < reserved_d:
                raise TerminalHold("RESERVATION_DAY_CHANGED")
            if observed_d > reserved_d:
                raise Hold("RESERVATION_DAY_CHANGED")
            self._stops(now, row_budget_purpose(row) == "dev")
        except Hold as exc:
            self._settle(row, Decision("CANCELLED", exc.reason))
            raise
        recovered = None
        try:
            reply = self.send(body, key)
            if info := _diagnostics(reply):
                row["diagnostics"] = info
            outcome = _outcome(reply, self.clock.now(), row["action_cap"])
            decision, usage, searches = outcome
            if decision.reason == "CALL_INCOMPLETE":
                row["diagnostics"]["reported_tokens"] = asdict(usage)
                if (
                    searches
                    and info["tool_calls"] <= row["action_cap"]
                    and usage.inputs <= self.policy.max_inputs
                    and usage.outputs <= OUTPUT_LIMIT
                ):
                    recovered = _recover(reply.body["output"])
                    if recovered:
                        row["diagnostics"]["recovered_urls"] = len(recovered.items)
        except TimeoutError:
            row["diagnostics"] = {"transport": "TIMEOUT"}
            outcome = _unknown("OUTCOME_UNKNOWN")
        except Exception:
            outcome = Decision("UNKNOWN", "OUTCOME_UNKNOWN"), None, 0
        try:
            self._settle(row, *outcome)
        except Conflict:
            raise Hold("RESERVATION_CONFLICT") from None
        if row["reason"]:
            if recovered and row["reason"] == recovered.reason:
                self._check(reservation=row)
                return recovered
            raise Hold(row["reason"])
        self._check(reservation=row)
        return reply.body
