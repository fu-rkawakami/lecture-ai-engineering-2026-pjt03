"""Isolated ledgers for fixed responses and opt-in model probes. USD micros, rounded up once per individual request."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from dataclasses import field as dataclass_field
from datetime import date, datetime

from pjt03.adapters.dynamo import Conflict, Store
from pjt03.common.clock import JST, millis
from pjt03.common.config import (
    ConfigError,
    DailyLedger,
    OperationsLedger,
    PilotLedger,
    digest,
    encoded,
)
from pjt03.common.rehearsal import policy_day, rehearsal
from pjt03.editorial.selection import Hold
from pjt03.run_control.allocations import PROVIDER_LIMITS as PROVIDER_LIMITS
from pjt03.run_control.allocations import (
    effective_limit,
    provider_limit,
    reserve_share,
    settle_share,
    supplement,
    temporary_limits,
)
from pjt03.run_control.model_policy import request_issue

_OUTPUT_LIMITS = ("SELECT_OUTPUT_LIMIT", "ARTICLE_OUTPUT_LIMIT", "CHECK_OUTPUT_LIMIT")
REPAIR_POLICY = "owner-repair-v1"
MAX_DRAFT_EVENTS = 6  # Legacy, development and simulated batches.
SUPPLY_EDITION = date(2026, 12, 25)
_owner_supply = ContextVar("owner_window_supply", default=None)


def budgeted_supply(settings, day):
    """Only the scheduled operation may exhaust the ranked list. Preserve past editions."""
    return policy_day(day) >= SUPPLY_EDITION and settings in (
        OperationsLedger("early"),
        OperationsLedger("daily"),
    )


def draft_slot_key(store, day: date, *, development: bool = False) -> str:
    """Return the exact draft slot key used by Budget.reserve for this store and day."""
    pk = "PROBE#" + day.isoformat()
    if type(store.settings) is OperationsLedger and (
        development
        or store.settings.purpose == "rehearsal"
        or store.partition(pk).removeprefix("DAILY#") != pk
    ):
        return "DEV_DRAFTS"
    return "DRAFTS"


def _owner_window_state(store, day: date) -> str:
    """Classify Window-backed shared_daily supply; raise Hold on any indeterminate state."""
    from pjt03.operations.owner_window import window
    from pjt03.operations.shared_run import Scoped

    if not isinstance(store, Scoped) or window(store) is None:
        return "out_of_scope"
    io = rehearsal.get()
    if io is None or io.store is not store:
        raise Hold("ROUTE_DENIED")
    marker = getattr(getattr(store, "run", None), "marker", None)
    if not isinstance(marker, dict) or marker.get("shared_daily") is not True:
        raise Hold("ROUTE_DENIED")
    if store.settings != OperationsLedger("early"):
        raise Hold("ROUTE_DENIED")
    try:
        store.check()
        binding = store.get("SETUP", "READY")
        if not binding or "paused" in binding or "revoked" in binding:
            raise Hold("PERMISSION_CHANGED")
        raw_policy = marker.get("policy_day")
        if (
            type(raw_policy) is not str
            or date.fromisoformat(raw_policy).isoformat() != raw_policy
            or io.policy_day != date.fromisoformat(raw_policy)
        ):
            raise Hold("PERMISSION_CHANGED")
    except Hold:
        raise
    except Exception:
        raise Hold("PERMISSION_CHANGED") from None
    if not budgeted_supply(store.settings, day):
        return "out_of_scope"
    return "eligible"


@contextmanager
def owner_window_supply(store, day: date, *, phase: str):
    """Opt only verified Window shared_daily initial/refill passes out of the 6-draft cap."""
    if phase not in ("initial", "refill"):
        raise Hold("ROUTE_DENIED")
    state = _owner_window_state(store, day)
    token = _owner_supply.set((store, day, phase) if state == "eligible" else None)
    try:
        yield state == "eligible"
    finally:
        _owner_supply.reset(token)


def check_provider_totals(total):
    # A pre-migration day with unattributed spend cannot fund new requests.
    accounts = total.get("providers", {}).values()
    for field in ("reserved", "spent"):
        if total[field + "_micro_usd"] != sum(a[field] for a in accounts):
            raise Hold("BUDGET_BLOCKED")


@dataclass(frozen=True)
class Usage:
    inputs: int
    visible: int
    thinking: int
    cache_read: int
    cache_write: int

    @property
    def outputs(self) -> int:
        return self.visible + self.thinking


@dataclass(frozen=True)
class Route:
    provider: str
    model: str
    effort: str
    input_nano_usd: int
    output_nano_usd: int

    def usage(
        self, *, inputs: int, outputs: int, thinking: int, cache_read: int, cache_write: int
    ) -> Usage:
        # OpenAI's output already includes reasoning. Gemini reports it separately.
        if (
            self.provider not in ("openai", "google", "bedrock")
            or not all(
                type(n) is int and n >= 0
                for n in (inputs, outputs, thinking, cache_read, cache_write)
            )
            or cache_read
            or cache_write
            or ((self.provider == "bedrock" or self.effort == "none") and thinking)
        ):
            raise Hold("USAGE_UNKNOWN")
        visible = outputs - thinking if self.provider == "openai" else outputs
        if visible < 0:
            raise Hold("USAGE_UNKNOWN")
        return Usage(inputs, visible, thinking, cache_read, cache_write)

    def micros(self, inputs: int, outputs: int) -> int:
        if not all(
            type(n) is int and n > 0 for n in (self.input_nano_usd, self.output_nano_usd)
        ) or not all(type(n) is int and n >= 0 for n in (inputs, outputs)):
            raise Hold("BUDGET_BLOCKED")
        return (self.input_nano_usd * inputs + self.output_nano_usd * outputs + 999) // 1000


HELIUM = Route("google", "gemini-helium", "high", 1500, 7500)
# Keep the previous price for historical receipts only.
NEON = Route("google", "gemini-4-neon", "low", 3000, 15000)
HYDROGEN = Route("google", "gemini-4-hydrogen", "low", 1500, 7500)
NOVA_LITE = Route("bedrock", "amazon.nova-lite-v1:0", "none", 60, 240)
ROUTES = {
    "select": Route("openai", "gpt-6-luna", "high", 100, 500),
    "article": HELIUM,
    "check": Route("openai", "gpt-6.2-sol", "high", 2000, 10000),
    "question": HELIUM,
}
# A model can serve multiple stages. Bind the stage independently on every request.
LUNA, SOL = ROUTES["select"], ROUTES["check"]
_TRIAL = {"select": LUNA, "article": SOL, "check": LUNA, "question": SOL}


_scheduled_store = ContextVar("scheduled_editorial_store", default=None)


@contextmanager
def scheduled_editorial(store, now):
    """Only the validated scheduler invocation can opt its own ledger into the trial."""
    enabled = (
        rehearsal.get() is None
        and type(store.settings) is OperationsLedger
        and store.settings.purpose in ("early", "daily")
        and temporary_limits(now.astimezone(JST).date().isoformat())
    )
    with _scheduled_store.set(store if enabled else None):
        yield


def openai_editorial():
    return rehearsal.get() is not None or _scheduled_store.get() is not None


def editorial_route(stage, *, repair_phase=None, rewrite_version=None, correction_version=None):
    if not openai_editorial():
        return ROUTES[stage]
    return _trial_route(stage, repair_phase, rewrite_version, correction_version)


def _trial_route(stage, repair_phase, rewrite_version, correction_version):
    if stage == "article" and (
        repair_phase in ("repair", "targeted")
        or rewrite_version is not None
        or correction_version is not None
    ):
        return LUNA
    return _TRIAL[stage]


# These exact historical combinations may settle old tickets but never start new requests.
_PREVIOUS_HELIUM = Route("google", "gemini-helium", "low", 1500, 7500)
_SETTLEMENT_ONLY = {
    "select": (Route("openai", "gpt-6-luna", "low", 100, 500),),
    "article": (NEON, _PREVIOUS_HELIUM),
    "check": (Route("openai", "gpt-6.2-sol", "medium", 2000, 10000),),
    "question": (NEON, _PREVIOUS_HELIUM),
}
_APPROVED_ROUTES = {
    "select": (ROUTES["select"],),
    "article": (HELIUM, NOVA_LITE),
    "check": (ROUTES["check"],),
    "question": (HELIUM, HYDROGEN),
}


def _approved_route(stage: str, route: Route | None, *, settlement=False) -> Route:
    selected = ROUTES[stage] if route is None else route
    if not isinstance(selected, Route) or not all(
        type(n) is int for n in (selected.input_nano_usd, selected.output_nano_usd)
    ):
        raise Hold("ROUTE_DENIED")
    if settlement and selected in _SETTLEMENT_ONLY.get(stage, ()):
        return selected
    if selected not in _APPROVED_ROUTES[stage]:
        raise Hold("ROUTE_DENIED")
    return selected


# Fictional token counts for the cost example, not measurements or per-request limits.
EXAMPLE_TOKENS = {
    "select": (2400, 400),
    "article": (2000, 900),
    "check": (2600, 600),
    "question": (2500, 1200),
}


def _repair_key(event_id, stage):
    # A policy change or prompt change must never create a second repair slot.
    return digest(encoded(["auto_repair", event_id, stage]))


def exhausted_check(store, day, event_id):
    """Only an accounted first check with its entire allowance spent reasoning."""
    pk = "PROBE#" + day.isoformat()
    key = digest(encoded([event_id, "check", None]))
    run = store.get(pk, "RUN#" + key)
    if (
        run.get("status") != "SETTLED"
        or run.get("repair_policy") != REPAIR_POLICY
        or run.get("repair_phase") != "initial"
        or run.get("route") != asdict(editorial_route("check"))
        or store.get(pk, "RUN#" + _repair_key(event_id, "article"))
        or store.get(pk, "RUN#" + _repair_key(event_id, "check"))
        or store.get("NEWS", event_id)
    ):
        return False
    attempt = store.get(pk, Attempt(pk, key, run["attempt_no"]).sk)
    usage = attempt.get("usage", {})
    return (
        attempt.get("event_id") == event_id
        and attempt.get("stage") == "check"
        and attempt.get("outcome") == "DONE"
        and attempt.get("status") == "SETTLED"
        and attempt.get("output_hash") == ""
        and attempt.get("request_hash") == run["request_hash"]
        and usage.get("visible") == 0
        and usage.get("thinking") in (4096, 8192)
        and run.get("max_output", 4096) == attempt.get("max_output", 4096) == usage["thinking"]
        and attempt.get("reserved_micro_usd")
        == editorial_route("check").micros(12288, usage["thinking"])
    )


def exhausted_article(store, day, event_id):
    return exhausted_replay(store, day, event_id, "article")


def exhausted_replay(store, day, event_id, stage):
    """Require the actual billed response and no usable text, not a client-reported error."""
    if store.settings != OperationsLedger("early") or day != date(2026, 12, 23):
        return False
    if stage not in ("article", "check"):
        return False
    cap = 16384 if stage == "article" else 8192
    binding = store.get("SETUP", "READY")
    if event_id not in binding.get("fact_replay", {}) or store.get("NEWS", event_id):
        return False
    pk = "PROBE#" + str(day)
    key = digest(encoded([event_id, stage, None]))
    run = store.get(pk, "RUN#" + key)
    if run.get("status") != "SETTLED" or run.get("repair_policy") != REPAIR_POLICY:
        return False
    a = store.get(pk, Attempt(pk, key, run["attempt_no"]).sk)
    usage = a.get("usage", {})
    return (
        a.get("outcome") == "DONE"
        and a.get("status") == "SETTLED"
        and a.get("stage") == stage
        and a.get("event_id") == event_id
        and a.get("route") == asdict(ROUTES[stage])
        and a.get("simulated") is False
        and a.get("request_hash") == run.get("request_hash")
        and a.get("output_hash") == ""
        and a.get("repair_phase") == "initial"
        and a.get("max_output") == cap
        and usage.get("visible", 0) + usage.get("thinking", 0) == cap
        and not a.get("overrun")
        and not store.get("CACHE", a["request_hash"])
    )


def can_repair(store, day, event, sender):
    """Resume pre-policy drafts with their original cache and no additional calls."""
    if (
        store.settings != OperationsLedger("early")
        or getattr(sender, "recovery_day", None) is not None
        or getattr(sender, "comparison", False)
        or getattr(sender, "short_record", False)
    ):
        return False
    key = digest(encoded([event.event_id, "article", None]))
    initial = store.get("PROBE#" + day.isoformat(), "RUN#" + key)
    return not initial or initial.get("repair_policy") == REPAIR_POLICY


class TerminalHold(Hold):
    """Permanent stop/exhaustion/unverified state; must never turn into a Pause retry."""


class _FreshReservation:
    """In-memory single-use proof that this synchronous call acquired a new reservation."""

    __slots__ = (
        "store_id",
        "pk",
        "key",
        "number",
        "request_hash",
        "cost_day",
        "run_id",
        "day",
        "used",
    )

    def __init__(
        self,
        store_id: int,
        pk: str,
        key: str,
        number: int,
        request_hash: str,
        cost_day: str,
        run_id: str,
        day: str,
    ):
        self.store_id = store_id
        self.pk = pk
        self.key = key
        self.number = number
        self.request_hash = request_hash
        self.cost_day = cost_day
        self.run_id = run_id
        self.day = day
        self.used = False


def _rollover_cancel_sk(key: str, number: int) -> str:
    return f"ROLLOVER_CANCEL#{key}#{number}"


def _strict_iso_date(value: object) -> date:
    if type(value) is not str:
        raise TerminalHold("OUTCOME_UNKNOWN")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise TerminalHold("OUTCOME_UNKNOWN") from None
    if parsed.isoformat() != value:
        raise TerminalHold("OUTCOME_UNKNOWN")
    return parsed


def _is_window_shared_store(store) -> bool:
    from pjt03.operations.owner_window import window
    from pjt03.operations.shared_run import Scoped

    if not isinstance(store, Scoped) or window(store) is None:
        return False
    marker = getattr(getattr(store, "run", None), "marker", None)
    return isinstance(marker, dict) and marker.get("shared_daily") is True


def _verified_window_shared(store) -> tuple[str, str]:
    """Re-verify an active Window-backed shared_daily scope and return (run_id, real_jst_day)."""
    from pjt03.operations.owner_window import Window, window
    from pjt03.operations.shared_run import Scoped

    if not isinstance(store, Scoped) or not isinstance(store.run.base, Window):
        raise TerminalHold("ROUTE_DENIED")
    if window(store) is None or store.settings != OperationsLedger("early"):
        raise TerminalHold("ROUTE_DENIED")
    io = rehearsal.get()
    if io is None or io.store is not store:
        raise TerminalHold("ROUTE_DENIED")
    marker = getattr(getattr(store, "run", None), "marker", None)
    if (
        not isinstance(marker, dict)
        or marker.get("shared_daily") is not True
        or marker.get("run_id") != store.run.base.run_id
    ):
        raise TerminalHold("ROUTE_DENIED")
    try:
        store.check()
        binding = store.get("SETUP", "READY")
    except Hold:
        raise
    except Exception:
        raise TerminalHold("PERMISSION_CHANGED") from None
    if not binding or "paused" in binding or "revoked" in binding:
        raise TerminalHold("PERMISSION_CHANGED")
    real_day = store.run.clock.now().astimezone(JST).date().isoformat()
    return marker["run_id"], real_day


@dataclass(frozen=True)
class Attempt:
    pk: str
    key: str
    number: int
    _fresh_token: _FreshReservation | None = dataclass_field(
        default=None, repr=False, compare=False
    )

    @property
    def sk(self):
        return f"TRY#{self.key}#{self.number}"


@dataclass(frozen=True)
class Budget:
    store: Store
    limit_micro_usd: int | None
    max_inputs: int
    max_outputs: int

    def __post_init__(self):
        conf = self.store.settings
        if (
            type(conf) in (DailyLedger, OperationsLedger)
            and conf.purpose in ("daily", "rehearsal", "early")
            and self.store.table == conf.table
        ):
            return
        if type(conf) is PilotLedger and self.store.table == PilotLedger.table:
            return
        if conf.env != "local" or conf.purpose != "dev" or conf.fetch_enabled:
            raise ConfigError("PURPOSE_DENIED")

    def _commit(self, *rows):
        try:
            self.store.commit(*rows)
        except Conflict:
            raise Hold("RESERVATION_CONFLICT") from None

    def is_fresh_reservation(
        self,
        ticket: object,
        day: date,
        event_id: str,
        stage: str,
        request_hash: str,
    ) -> bool:
        if not isinstance(ticket, Attempt):
            return False
        token = ticket._fresh_token
        if (
            not isinstance(token, _FreshReservation)
            or token.used
            or token.store_id != id(self.store)
            or token.pk != ticket.pk
            or ticket.pk != "PROBE#" + day.isoformat()
            or token.key != ticket.key
            or token.number != ticket.number
            or token.request_hash != request_hash
            or token.day != day.isoformat()
        ):
            return False
        marker = getattr(getattr(getattr(self.store, "run", None), "marker", None), "get", None)
        if marker is None or marker("run_id") != token.run_id:
            return False
        return True

    def consume_fresh_reservation(
        self,
        ticket: Attempt,
        day: date,
        event_id: str,
        stage: str,
        request_hash: str,
    ) -> None:
        if not self.is_fresh_reservation(ticket, day, event_id, stage, request_hash):
            raise TerminalHold("OUTCOME_UNKNOWN")
        ticket._fresh_token.used = True

    def _rollover_cancel_confirmed(
        self,
        ticket: Attempt,
        *,
        run_id: str,
        day: date,
        event_id: str,
        stage: str,
        request_hash: str,
        reserved_cost_day: str,
        observed_real_day: str,
        rollover_sk: str,
        expected_resumable: bool,
    ) -> bool:
        try:
            record = self.store.get(ticket.pk, rollover_sk)
            row = self.store.get(ticket.pk, ticket.sk)
            run = self.store.get(ticket.pk, "RUN#" + ticket.key)
            pending_key = "PENDING#" + digest(encoded([event_id, stage]))
            pending = self.store.get("PROBE_PENDING", pending_key)
        except Exception:
            return False
        if not (
            record
            and record.get("kind") == "PRE_SEND_DAY_ROLLOVER_CANCEL"
            and record.get("unsent") is True
            and record.get("resumable") is expected_resumable
            and record.get("consumed") is False
            and record.get("successor_attempt_no") is None
            and record.get("run_id") == run_id
            and record.get("day") == day.isoformat()
            and record.get("event_id") == event_id
            and record.get("stage") == stage
            and record.get("key") == ticket.key
            and record.get("attempt_no") == ticket.number
            and record.get("request_hash") == request_hash
            and record.get("reserved_cost_day") == reserved_cost_day
            and record.get("observed_real_day") == observed_real_day
        ):
            return False
        if not (
            row
            and row.get("status") == "SETTLED"
            and row.get("outcome") == "CANCELLED"
            and row.get("actual_micro_usd") == 0
            and row.get("rollover_cancel_sk") == rollover_sk
            and row.get("cost_day") == reserved_cost_day
            and row.get("request_hash") == request_hash
        ):
            return False
        expected_status = "WAITING" if expected_resumable else "STOPPED"
        expected_run_sk = rollover_sk if expected_resumable else None
        if not (
            run
            and run.get("attempt_no") == ticket.number
            and run.get("status") == expected_status
            and run.get("rollover_cancel_sk") == expected_run_sk
        ):
            return False
        if pending.get("active") == ticket.key:
            return False
        return True

    def cancel_day_rollover(
        self,
        ticket: Attempt,
        now: datetime,
        *,
        day: date,
        event_id: str,
        stage: str,
        request_hash: str,
        observed_real_day: str,
    ) -> bool:
        """Atomically cancel an unsent Window shared_daily reservation across a real JST rollover."""
        if not self.is_fresh_reservation(ticket, day, event_id, stage, request_hash):
            raise TerminalHold("ROUTE_DENIED")
        token = ticket._fresh_token
        # Consume immediately so neither success nor any failure path can reuse this token.
        token.used = True
        run_id, current_real_day = _verified_window_shared(self.store)
        if token.run_id != run_id:
            raise TerminalHold("ROUTE_DENIED")
        reserved_d = _strict_iso_date(token.cost_day)
        observed_d = _strict_iso_date(observed_real_day)
        if observed_real_day != current_real_day or observed_d <= reserved_d:
            raise TerminalHold("RESERVATION_DAY_CHANGED")
        row = self.store.get(ticket.pk, ticket.sk)
        run = self.store.get(ticket.pk, "RUN#" + ticket.key)
        pending_key = "PENDING#" + digest(encoded([event_id, stage]))
        pending = self.store.get("PROBE_PENDING", pending_key)
        total_pk = "PROBE_DAY#" + token.cost_day
        total = self.store.get(total_pk, "TOTAL")
        if row:
            _strict_iso_date(row.get("cost_day"))
        if (
            not row
            or not run
            or not total
            or row.get("status") != "RESERVED"
            or run.get("status") != "RESERVED"
            or run.get("attempt_no") != ticket.number
            or row.get("simulated") is not False
            or row.get("comparison")
            or row.get("development") is not True
            or row.get("event_id") != event_id
            or row.get("stage") != stage
            or row.get("request_hash") != request_hash
            or run.get("request_hash") != request_hash
            or row.get("cost_day") != token.cost_day
            or row.get("route") != run.get("route")
            or pending.get("active") != ticket.key
        ):
            raise TerminalHold("OUTCOME_UNKNOWN")
        route = Route(**row["route"])
        amount = row["reserved_micro_usd"]
        if (
            total.get("reserved_micro_usd", -1) < amount
            or total.get("providers", {}).get(route.provider, {}).get("reserved", -1) < amount
        ):
            raise TerminalHold("OUTCOME_UNKNOWN")
        at = millis(now)
        resumable = ticket.number < 3
        rollover_sk = _rollover_cancel_sk(ticket.key, ticket.number)
        total["reserved_micro_usd"] -= amount
        settle_share(total, row, route.provider, 0)
        provider = total["providers"][route.provider]
        provider["reserved"] -= amount
        row.update(
            status="SETTLED",
            outcome="CANCELLED",
            finished_at=at,
            actual_micro_usd=0,
            overrun_micro_usd=0,
            reason="RESERVATION_DAY_CHANGED",
            rollover_cancel_sk=rollover_sk,
        )
        if resumable:
            run.update(status="WAITING", retry_at=0, rollover_cancel_sk=rollover_sk)
        else:
            run.pop("rollover_cancel_sk", None)
            run.update(status="STOPPED")
        pending.pop("active")
        record = dict(
            pk=ticket.pk,
            sk=rollover_sk,
            kind="PRE_SEND_DAY_ROLLOVER_CANCEL",
            run_id=run_id,
            day=day.isoformat(),
            event_id=event_id,
            stage=stage,
            key=ticket.key,
            attempt_no=ticket.number,
            request_hash=request_hash,
            route=row["route"],
            reserved_cost_day=row["cost_day"],
            observed_real_day=observed_real_day,
            cancelled_at=at,
            unsent=True,
            resumable=resumable,
            consumed=False,
        )
        try:
            self.store.commit(run, row, total, pending, record)
        except Conflict:
            raise TerminalHold("RESERVATION_CONFLICT") from None
        except Exception:
            if self._rollover_cancel_confirmed(
                ticket,
                run_id=run_id,
                day=day,
                event_id=event_id,
                stage=stage,
                request_hash=request_hash,
                reserved_cost_day=row["cost_day"],
                observed_real_day=observed_real_day,
                rollover_sk=rollover_sk,
                expected_resumable=resumable,
            ):
                return resumable
            raise TerminalHold("OUTCOME_UNKNOWN") from None
        return resumable

    def reserve(
        self,
        day: date,
        now: datetime,
        event_id: str,
        stage: str,
        request_hash: str,
        *,
        route: Route | None = None,
        simulated: bool = True,
        review_version: int | None = None,
        comparison: bool = False,
        development: bool = False,
        rewrite_version: int | None = None,
        correction_version: int | None = None,
        repair_phase: str | None = None,
        retry_truncated: bool = False,
    ) -> Attempt:
        if (
            not all(
                type(n) is int and n > 0
                for n in (self.limit_micro_usd, self.max_inputs, self.max_outputs)
            )
            or stage not in ROUTES
        ):
            raise Hold("BUDGET_BLOCKED")
        if type(simulated) is not bool or type(development) is not bool:
            raise Hold("ROUTE_DENIED")
        expected = editorial_route(
            stage,
            repair_phase=repair_phase,
            rewrite_version=rewrite_version,
            correction_version=correction_version,
        )
        cost_day = now.astimezone(JST).date().isoformat()
        trial = openai_editorial()
        window_shared = not simulated and not comparison and _is_window_shared_store(self.store)
        window_run_id = ""
        if trial:
            io = rehearsal.get()
            if io is not None:
                authorized = io.store is self.store and self.store.settings == OperationsLedger(
                    "early"
                )
                from pjt03.operations.owner_window import window

                if authorized and window(self.store):
                    try:
                        self.store.check()
                        binding = self.store.get("SETUP", "READY")
                    except Hold:
                        raise
                    except Exception:
                        raise Hold("PERMISSION_CHANGED") from None
                    if not binding or "paused" in binding or "revoked" in binding:
                        raise Hold("PERMISSION_CHANGED")
                    development = True
                    cost_day = io.store.run.clock.now().astimezone(JST).date().isoformat()
                    if window_shared:
                        window_run_id, _ = _verified_window_shared(self.store)
            else:
                authorized = _scheduled_store.get() is self.store
                if authorized and not temporary_limits(cost_day):
                    raise Hold("RESERVATION_DAY_CHANGED")
            if not authorized or simulated or type(route) is not Route or route != expected:
                raise Hold("ROUTE_DENIED")
            selected = expected
        else:
            selected = _approved_route(stage, route)
        if window_shared and not window_run_id:
            window_run_id, _ = _verified_window_shared(self.store)
        amount = selected.micros(self.max_inputs, self.max_outputs)
        now_ms = millis(now)
        pk = ("EDIT#" if simulated else "PROBE#") + day.isoformat()
        if review_version is not None and (
            stage != "check" or simulated or type(review_version) is not int or review_version < 1
        ):
            raise Hold("ROUTE_DENIED")
        key = digest(encoded([event_id, stage, request_hash if simulated else review_version]))
        if correction_version is not None:
            if (
                type(correction_version) is not int
                or correction_version < 1
                or stage != "article"
                or simulated
                or comparison is not False
                or review_version is not None
                or rewrite_version is not None
                or repair_phase is not None
                or self.store.settings != OperationsLedger("early")
            ):
                raise Hold("ROUTE_DENIED")
            row = self.store.get("CACHE", f"RELEASE_HOLD#{day}#{event_id}").get("draft", {})
            if (
                row.get("review_version") != correction_version
                or row.get("lease_until", 0) <= now_ms
                or row.get("sk") != event_id
                or row.get("due") != str(day)
                or not (
                    row.get("proposal_set", {}).get("state") == "PROPOSING"
                    or row.get("pending_revision")
                    and "candidate" not in row
                )
            ):
                raise Hold("REVISION_MISMATCH")
            key = digest(encoded(["release_generation", event_id, correction_version]))
        if repair_phase is not None:
            if (
                self.store.settings != OperationsLedger("early")
                or repair_phase not in ("initial", "repair", "editor_check", "targeted")
                or stage not in ("article", "check", "question")
                or simulated
                or comparison is not False
                or review_version is not None
                or rewrite_version is not None
                or selected != expected
            ):
                raise Hold("ROUTE_DENIED")
            if repair_phase == "targeted":
                # Exactly one follow-up per stage, for a known, settled correction.
                binding = self.store.get("SETUP", "READY")
                job = self.store.get("CACHE", "FACT_REPLAY#" + event_id)
                if (
                    day != date(2026, 12, 23)
                    or development
                    or binding.get("fact_replay", {}).get(event_id)
                    != digest(encoded(job.get("spec")))
                    or job.get("state") != "STARTED"
                    or job.get("targeted") is not True
                    or self.store.get("NEWS", event_id)
                ):
                    raise Hold("REVISION_MISMATCH")
                previous_key = (
                    _repair_key(event_id, "check")
                    if stage == "article"
                    else digest(
                        encoded(["targeted", event_id, "article" if stage == "check" else "check"])
                    )
                )
                previous = self.store.get(pk, "RUN#" + previous_key)
                if (
                    previous.get("status") != "SETTLED"
                    or previous.get("repair_policy") != REPAIR_POLICY
                ):
                    raise Hold("REVISION_MISMATCH")
                key = digest(encoded(["targeted", event_id, stage]))
            if repair_phase == "editor_check":
                if stage != "check" or not exhausted_check(self.store, day, event_id):
                    raise Hold("REVISION_MISMATCH")
                key = _repair_key(event_id, stage)
            if repair_phase == "repair":
                prior = {
                    "article": digest(encoded([event_id, "check", None])),
                    "check": _repair_key(event_id, "article"),
                    "question": _repair_key(event_id, "check"),
                }[stage]
                previous = self.store.get(pk, "RUN#" + prior)
                if (
                    previous.get("status") != "SETTLED"
                    or previous.get("repair_policy") != REPAIR_POLICY
                    or self.store.get("NEWS", event_id)
                ):
                    raise Hold("REVISION_MISMATCH")
                key = _repair_key(event_id, stage)
        if retry_truncated:
            if (
                retry_truncated is not True
                or simulated
                or stage not in ("article", "check")
                or repair_phase != "initial"
                or self.max_outputs != (24576 if stage == "article" else 12288)
                or day != date(2026, 12, 23)
                or not exhausted_replay(self.store, day, event_id, stage)
            ):
                raise Hold("RETRY_BLOCKED")
            key = digest(encoded([f"replay-extended-{stage}", event_id, stage]))
        if rewrite_version is not None:
            current = self.store.get("NEWS", event_id)
            if (
                type(rewrite_version) is not int
                or rewrite_version < 1
                or comparison is not False
                or simulated
                or review_version is not None
                or stage not in ("article", "check", "question")
                or current.get("state") != "REWRITE"
                or current.get("rewrite_version") != rewrite_version
                or current.get("due") != day.isoformat()
                or not current.get("rewrite_used")
            ):
                raise Hold("REVISION_MISMATCH")
            # One rewrite per issue and event. Keep the pending lock and daily
            # provider counters shared with the first draft, even on restart.
            key = digest(encoded(["rewrite", event_id, stage]))
        if comparison is not False:
            # One separately identifiable comparison per settled production operation.
            # Pending requests, issue draft slots and provider limits remain shared.
            if (
                comparison is not True
                or simulated
                or review_version is not None
                or self.store.settings != OperationsLedger("early")
                or stage not in ("select", "article", "check")
            ):
                raise Hold("ROUTE_DENIED")
            previous = self.store.get(pk, "RUN#" + key)
            if (
                previous.get("status") != "SETTLED"
                or previous.get("route") != asdict(selected)
                or previous.get("request_hash") == request_hash
            ):
                raise Hold("COMPARISON_DENIED")
            key = digest(encoded(["comparison", event_id, stage]))
        run = self.store.get(pk, "RUN#" + key) or dict(
            pk=pk, sk="RUN#" + key, attempt_no=0, status="READY"
        )
        if run["status"] in ("RESERVED", "UNKNOWN"):
            raise Hold("OUTCOME_UNKNOWN")
        if run["status"] == "SETTLED":
            # Replaying the same pass must not hide a known terminal output failure.
            if (
                run.get("request_hash") == request_hash
                and run.get("output_limit") in _OUTPUT_LIMITS
            ):
                raise Hold(run["output_limit"])
            raise Hold("ALREADY_SETTLED")
        if repair_phase in ("repair", "editor_check", "targeted") and run["status"] == "STOPPED":
            # A later interruption of another story must not pause on this
            # completed failure forever or send the same correction again.
            prior = self.store.get(pk, Attempt(pk, key, run["attempt_no"]).sk)
            raise Hold(prior.get("reason") or "ROUTE_BLOCKED")
        if type(self.store.settings) is OperationsLedger:
            # Historical owner probes use an isolated run partition but share TOTAL.
            development = bool(
                development
                or comparison
                or self.store.settings.purpose == "rehearsal"
                or self.store.partition(pk).removeprefix("DAILY#") != pk
            )
        dev_stop = None
        stop_row = None
        if not simulated:
            if development and type(self.store.settings) is OperationsLedger:
                scope = "dev_" + selected.provider
                dev_stop = self.store.get("PROBE_STOP", scope) or dict(pk="PROBE_STOP", sk=scope)
                if dev_stop.get("stopped"):
                    raise Hold("ROUTE_BLOCKED")
                if dev_stop.get("retry_at", 0) > now_ms:
                    raise Hold("RETRY_BLOCKED")
            stop_row = self.store.get("PROBE_STOP", selected.provider) or dict(
                pk="PROBE_STOP", sk=selected.provider, stopped=False
            )
            if stop_row.get("retry_at", 0) > now_ms:
                raise Hold("RETRY_BLOCKED")
            if stop_row.get("stopped"):
                reason = stop_row.get("reason")
                raise Hold(
                    reason
                    if reason in ("AUTH_BLOCKED", "BILLING_BLOCKED", "COST_OVERRUN")
                    else "ROUTE_BLOCKED"
                )
        rollover_record = None
        rollover_sk = run.get("rollover_cancel_sk")
        if rollover_sk is not None:
            if not window_shared:
                raise TerminalHold("ROUTE_DENIED")
            if run["status"] != "WAITING":
                raise TerminalHold("OUTCOME_UNKNOWN")
            if run["attempt_no"] >= 3:
                raise TerminalHold("RETRY_BLOCKED")
            if now_ms < run.get("retry_at", 0):
                raise Hold("RETRY_BLOCKED")
            expected_sk = _rollover_cancel_sk(key, run["attempt_no"])
            if rollover_sk != expected_sk:
                raise TerminalHold("OUTCOME_UNKNOWN")
            rec = self.store.get(pk, expected_sk)
            prior = self.store.get(pk, Attempt(pk, key, run["attempt_no"]).sk)
            if (
                not rec
                or not prior
                or rec.get("kind") != "PRE_SEND_DAY_ROLLOVER_CANCEL"
                or rec.get("unsent") is not True
                or rec.get("resumable") is not True
                or rec.get("consumed") is not False
                or rec.get("successor_attempt_no") is not None
                or rec.get("run_id") != window_run_id
                or rec.get("day") != day.isoformat()
                or rec.get("event_id") != event_id
                or rec.get("stage") != stage
                or rec.get("key") != key
                or rec.get("attempt_no") != run["attempt_no"]
                or rec.get("request_hash") != request_hash
                or run.get("request_hash") != request_hash
                or prior.get("request_hash") != request_hash
                or rec.get("route") != asdict(selected)
                or run.get("route") != asdict(selected)
                or prior.get("route") != asdict(selected)
                or prior.get("status") != "SETTLED"
                or prior.get("outcome") != "CANCELLED"
                or prior.get("actual_micro_usd") != 0
                or prior.get("rollover_cancel_sk") != expected_sk
                or prior.get("cost_day") != rec.get("reserved_cost_day")
            ):
                raise TerminalHold("OUTCOME_UNKNOWN")
            reserved_d = _strict_iso_date(rec.get("reserved_cost_day"))
            observed_d = _strict_iso_date(rec.get("observed_real_day"))
            current_d = _strict_iso_date(cost_day)
            if not (reserved_d < observed_d <= current_d):
                raise TerminalHold("RESERVATION_DAY_CHANGED")
            rollover_record = rec
        else:
            if window_shared and (run["status"] == "STOPPED" or run["attempt_no"] >= 3):
                raise TerminalHold("RETRY_BLOCKED")
            if (
                run["status"] not in ("READY", "WAITING")
                or run["attempt_no"] >= 3
                or now_ms < run.get("retry_at", 0)
            ):
                raise Hold("RETRY_BLOCKED")
            if window_shared and run["status"] == "WAITING" and run["attempt_no"] > 0:
                prior = self.store.get(pk, Attempt(pk, key, run["attempt_no"]).sk)
                if prior.get("outcome") != "TEMPORARY_FAILURE":
                    raise TerminalHold("OUTCOME_UNKNOWN")
        if run.get("request_hash", request_hash) != request_hash:
            raise Hold("REVISION_MISMATCH")
        if "route" in run and run["route"] != asdict(selected):
            raise Hold("ROUTE_DENIED")
        # A changed prompt or setting must not evade an unresolved attempt.
        pending_key = "PENDING#" + digest(encoded([event_id, stage]))
        pending_pk = pk if simulated else "PROBE_PENDING"
        pending = self.store.get(pending_pk, pending_key) or dict(pk=pending_pk, sk=pending_key)
        if pending.get("active"):
            raise Hold("OUTCOME_UNKNOWN")
        if review_version is not None and run["attempt_no"] == 0:
            # A confirmed no-charge retry belongs to the same review request.
            if pending.get("rechecks", 0) >= 3:
                raise Hold("RECHECK_LIMIT")
            pending.update(rechecks=pending.get("rechecks", 0) + 1)
        pending.update(active=key)
        total_pk = ("DAY#" if simulated else "PROBE_DAY#") + cost_day
        total = self.store.get(total_pk, "TOTAL") or dict(
            pk=total_pk,
            sk="TOTAL",
            spent_micro_usd=0,
            reserved_micro_usd=0,
            limit_micro_usd=self.limit_micro_usd,
        )
        ceiling_total = (
            effective_limit(self.limit_micro_usd, day=cost_day)
            if not simulated
            else self.limit_micro_usd
        )
        if (
            total["limit_micro_usd"] != self.limit_micro_usd
            or total["reserved_micro_usd"] + total["spent_micro_usd"] + amount > ceiling_total
        ):
            raise Hold("BUDGET_BLOCKED")
        ceiling = provider_limit(total, selected.provider, day=None if simulated else cost_day)
        if not simulated and selected.provider == "google" and ceiling == 0:
            raise Hold("BUDGET_BLOCKED")
        if type(self.store.settings) is OperationsLedger:
            check_provider_totals(total)
            if (
                selected.provider == "google"
                and not development
                and not simulated
                and self.store.settings == OperationsLedger("early")
                and day == date(2026, 12, 23)
                and stage in ("article", "question")
                and repair_phase in ("initial", "repair")
            ):
                extra, authorized = supplement(total)
                if event_id in authorized:
                    ceiling += extra
            provider = total.setdefault("providers", {}).setdefault(
                selected.provider, dict(reserved=0, spent=0)
            )
            if provider["reserved"] + provider["spent"] + amount > ceiling:
                raise Hold("BUDGET_BLOCKED")
            reserve_share(
                total,
                selected.provider,
                amount,
                development=development,
                day=None if simulated else cost_day,
            )
            provider["reserved"] += amount
        total["reserved_micro_usd"] += amount
        run.update(
            status="RESERVED",
            max_output=self.max_outputs,
            attempt_no=run["attempt_no"] + 1,
            route=asdict(selected),
            request_hash=request_hash,
        )
        if repair_phase is not None:
            run.update(repair_policy=REPAIR_POLICY, repair_phase=repair_phase)
        if rollover_record is not None:
            run.pop("rollover_cancel_sk", None)
            rollover_record.update(
                consumed=True,
                successor_attempt_no=run["attempt_no"],
                consumed_at=now_ms,
                successor_cost_day=cost_day,
            )
        token = (
            _FreshReservation(
                id(self.store),
                pk,
                key,
                run["attempt_no"],
                request_hash,
                cost_day,
                window_run_id,
                day.isoformat(),
            )
            if window_shared
            else None
        )
        ticket = Attempt(pk, key, run["attempt_no"], _fresh_token=token)
        attempt = dict(
            pk=pk,
            sk=ticket.sk,
            event_id=event_id,
            stage=stage,
            route=asdict(selected),
            request_hash=request_hash,
            cost_day=cost_day,
            reserved_at=now_ms,
            max_output=self.max_outputs,
            reserved_micro_usd=amount,
            status="RESERVED",
            simulated=simulated,
        )
        if trial:
            attempt["editorial_trial"] = True
        if type(self.store.settings) is OperationsLedger:
            attempt["development"] = development
        if repair_phase is not None:
            attempt.update(repair_phase=repair_phase, repair_policy=REPAIR_POLICY)
        if correction_version is not None:
            attempt["correction_version"] = correction_version
        if rewrite_version is not None:
            attempt["rewrite_version"] = rewrite_version
        if comparison:
            attempt["comparison"] = True
        changes = [run, attempt, total, pending]
        if rollover_record is not None:
            changes.append(rollover_record)
        if stop_row is not None:
            changes.append(stop_row)
        if dev_stop is not None:
            changes.append(dev_stop)
        if stage == "article":
            slot_key = (
                "DRAFTS" if simulated else draft_slot_key(self.store, day, development=development)
            )
            slots = self.store.get(pk, slot_key) or dict(pk=pk, sk=slot_key, events=[])
            if event_id not in slots["events"]:
                active_supply = _owner_supply.get()
                allow_owner_supply = False
                if active_supply is not None:
                    ctx_store, ctx_day, ctx_phase = active_supply
                    if (
                        ctx_store is not self.store
                        or ctx_day != day
                        or ctx_phase not in ("initial", "refill")
                    ):
                        raise Hold("ROUTE_DENIED")
                    if (
                        not simulated
                        and not comparison
                        and rewrite_version is None
                        and correction_version is None
                        and repair_phase in (None, "initial")
                    ):
                        if _owner_window_state(self.store, day) != "eligible":
                            raise Hold("ROUTE_DENIED")
                        allow_owner_supply = True
                if len(slots["events"]) >= MAX_DRAFT_EVENTS and (
                    simulated
                    or comparison
                    or (development and not allow_owner_supply)
                    or not budgeted_supply(self.store.settings, day)
                ):
                    raise Hold("DRAFT_LIMIT")
                slots["events"].append(event_id)
                changes.append(slots)
        self._commit(*changes)
        return ticket

    def settle(
        self,
        ticket: Attempt,
        now: datetime,
        outcome: str,
        *,
        usage: Usage | None = None,
        retry_at: int = 0,
        output_hash: str = "",
        stop_route: bool = False,
        reason: str = "",
        failed_check: str = "",
        resolution: dict | None = None,
        bad_request: dict | None = None,
    ) -> int | None:
        """UNKNOWN keeps the reservation. Only a confirmed no-charge failure may retry."""
        if (
            type(stop_route) is not bool
            or type(reason) is not str
            or failed_check not in ("", "ENVELOPE", "JSON", "FIELDS", "VALUES")
            or (failed_check and outcome != "DONE")
            or type(retry_at) is not int
            or retry_at < 0
        ):
            raise Hold("INVALID_OUTCOME")
        row = self.store.get(ticket.pk, ticket.sk)
        run = self.store.get(ticket.pk, "RUN#" + ticket.key)
        if (
            not row
            or not run
            or run["attempt_no"] != ticket.number
            or row["status"] not in ("RESERVED", "UNKNOWN")
            or run["status"] != row["status"]
        ):
            raise Hold("ALREADY_SETTLED")
        pending_key = "PENDING#" + digest(encoded([row["event_id"], row["stage"]]))
        pending = self.store.get(ticket.pk if row["simulated"] else "PROBE_PENDING", pending_key)
        if pending.get("active") != ticket.key:
            raise Hold("RESERVATION_CONFLICT")
        if bad_request is not None:
            if outcome not in ("UNKNOWN", "STOPPED") or type(bad_request) is not dict:
                raise Hold("INVALID_OUTCOME")
            row["http_400"] = request_issue(
                bad_request.get("category"), bad_request.get("parameter")
            )
        if outcome == "UNKNOWN":
            if usage is not None or stop_route:
                raise Hold("INVALID_OUTCOME")
            run["status"] = row["status"] = outcome
            if reason:
                row["reason"] = reason
            self._commit(run, row)
            return None
        if outcome not in ("DONE", "CHARGED_FAILURE", "TEMPORARY_FAILURE", "STOPPED", "CANCELLED"):
            raise Hold("INVALID_OUTCOME")
        if stop_route and outcome in ("DONE", "TEMPORARY_FAILURE"):
            raise Hold("INVALID_OUTCOME")
        at = millis(now)
        simulated = row.get("simulated", True)
        route = Route(**row["route"])
        if outcome in ("DONE", "CHARGED_FAILURE"):
            if (
                not isinstance(usage, Usage)
                or not all(type(n) is int and n >= 0 for n in asdict(usage).values())
                or usage.cache_read
                or usage.cache_write
                or ((route.provider == "bedrock" or route.effort == "none") and usage.thinking)
            ):
                raise Hold("USAGE_UNKNOWN")
            if row.get("editorial_trial") is True:
                expected = _trial_route(
                    row["stage"],
                    row.get("repair_phase"),
                    row.get("rewrite_version"),
                    row.get("correction_version"),
                )
                if route != expected or row["route"] != run.get("route"):
                    raise Hold("ROUTE_DENIED")
            else:
                _approved_route(row["stage"], route, settlement=True)
            actual = route.micros(usage.inputs, usage.outputs)
            row.update(usage=asdict(usage), output_hash=output_hash)
        else:
            if usage is not None:
                raise Hold("INVALID_OUTCOME")
            actual = 0
        total_pk = ("DAY#" if simulated else "PROBE_DAY#") + row["cost_day"]
        total = self.store.get(total_pk, "TOTAL")
        total["reserved_micro_usd"] -= row["reserved_micro_usd"]
        total["spent_micro_usd"] += actual
        if type(self.store.settings) is OperationsLedger and "providers" in total:
            settle_share(total, row, route.provider, actual)
            provider = total["providers"][route.provider]
            provider["reserved"] -= row["reserved_micro_usd"]
            provider["spent"] += actual
        # Settle the full amount and close the paid provider in the same transaction.
        # A fresh event, new prompt or date rollover must not bypass this stop.
        if not simulated and actual > row["reserved_micro_usd"]:
            stop_route, reason = True, "COST_OVERRUN"
        row.update(
            status="SETTLED",
            outcome=outcome,
            finished_at=at,
            actual_micro_usd=actual,
            overrun_micro_usd=max(0, actual - row["reserved_micro_usd"]),
        )
        if reason:
            row["reason"] = reason
        if outcome == "DONE" and reason in _OUTPUT_LIMITS:
            run["output_limit"] = reason
        if failed_check:
            row["failed_check"] = failed_check
        if (
            outcome == "TEMPORARY_FAILURE"
            and ticket.number < 3
            and row.get("repair_phase") not in ("repair", "editor_check", "targeted")
        ):
            run.update(status="WAITING", retry_at=max((at // 900000 + 1) * 900000, retry_at))
        else:
            run.update(status="SETTLED" if outcome == "DONE" and not stop_route else "STOPPED")
        pending.pop("active")
        changes = [run, row, total, pending]
        if resolution is not None:
            if (
                type(self.store.settings) not in (DailyLedger, OperationsLedger)
                or simulated
                or resolution.get("pk") != "RESOLUTION"
                or outcome not in ("CANCELLED", "CHARGED_FAILURE")
            ):
                raise Hold("INVALID_OUTCOME")
            changes.append(resolution)
        scope = route.provider
        if row.get("development") and reason not in ("AUTH_BLOCKED", "BILLING_BLOCKED"):
            scope = "dev_" + scope
        if not simulated and outcome == "TEMPORARY_FAILURE":
            pause = self.store.get("PROBE_STOP", scope) or dict(
                pk="PROBE_STOP", sk=scope, stopped=False
            )
            pause["retry_at"] = max(pause.get("retry_at", 0), retry_at)
            changes.append(pause)
        if stop_route and not simulated:
            stop_row = self.store.get("PROBE_STOP", scope) or dict(pk="PROBE_STOP", sk=scope)
            stop_row.update(
                stopped=True,
                reason=reason or stop_row.get("reason") or "ROUTE_BLOCKED",
                stopped_at=at,
            )
            changes.append(stop_row)
        self._commit(*changes)
        return actual

    def completed(
        self, day: date, event_id: str, stage: str, request_hash: str, *, simulated: bool = True
    ) -> dict:
        if type(simulated) is not bool:
            raise Hold("ROUTE_DENIED")
        pk = ("EDIT#" if simulated else "PROBE#") + day.isoformat()
        key = digest(encoded([event_id, stage, request_hash if simulated else None]))
        run = self.store.get(pk, "RUN#" + key)
        if run.get("status") != "SETTLED":
            raise Hold("OUTCOME_UNKNOWN")
        row = self.store.get(pk, Attempt(pk, key, run["attempt_no"]).sk)
        if row.get("simulated") is not simulated or row.get("request_hash") != request_hash:
            raise Hold("OUTCOME_UNKNOWN")
        return row

    def totals(self, day: date, *, simulated: bool = True) -> tuple[int, int]:
        """Never mix fixed-response estimates and paid usage."""
        if type(simulated) is not bool:
            raise Hold("ROUTE_DENIED")
        spent = pending = 0
        pk = ("EDIT#" if simulated else "PROBE#") + day.isoformat()
        for row in self.store.query(pk, "TRY#"):
            if row["status"] == "SETTLED":
                spent += row["actual_micro_usd"]
            else:
                pending += row["reserved_micro_usd"]
        return spent, pending
