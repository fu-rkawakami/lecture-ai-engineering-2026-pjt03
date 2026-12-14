"""Offline model cost rehearsal. USD micros, rounded up once per individual request."""

from dataclasses import asdict, dataclass
from datetime import date, datetime

from pjt03.adapters.dynamo import Conflict, Store
from pjt03.common.clock import JST, millis
from pjt03.common.config import ConfigError, digest, encoded
from pjt03.editorial.selection import Hold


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
            self.provider not in ("openai", "google")
            or not all(
                type(n) is int and n >= 0
                for n in (inputs, outputs, thinking, cache_read, cache_write)
            )
            or cache_read
            or cache_write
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


NEON = Route("google", "gemini-4-neon", "low", 3000, 15000)
HYDROGEN = Route("google", "gemini-4-hydrogen", "low", 1500, 7500)
ROUTES = {
    "select": Route("openai", "gpt-6-luna", "low", 100, 500),
    "article": NEON,
    "check": Route("openai", "gpt-6.2-sol", "medium", 2000, 10000),
    "question": NEON,
}
# Fictional token counts for the cost example, not measurements or per-request limits.
EXAMPLE_TOKENS = {
    "select": (2400, 400),
    "article": (2000, 900),
    "check": (2600, 600),
    "question": (2500, 1200),
}


@dataclass(frozen=True)
class Attempt:
    pk: str
    key: str
    number: int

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
        if conf.env != "local" or conf.purpose != "dev" or conf.fetch_enabled:
            raise ConfigError("PURPOSE_DENIED")

    def _commit(self, *rows):
        try:
            self.store.commit(*rows)
        except Conflict:
            raise Hold("RESERVATION_CONFLICT") from None

    def reserve(
        self, day: date, now: datetime, event_id: str, stage: str, request_hash: str
    ) -> Attempt:
        if (
            not all(
                type(n) is int and n > 0
                for n in (self.limit_micro_usd, self.max_inputs, self.max_outputs)
            )
            or stage not in ROUTES
        ):
            raise Hold("BUDGET_BLOCKED")
        route = ROUTES[stage]
        amount = route.micros(self.max_inputs, self.max_outputs)
        now_ms = millis(now)
        cost_day = now.astimezone(JST).date().isoformat()
        pk = "EDIT#" + day.isoformat()
        key = digest(encoded([event_id, stage, request_hash]))
        run = self.store.get(pk, "RUN#" + key) or dict(
            pk=pk, sk="RUN#" + key, attempt_no=0, status="READY"
        )
        if run["status"] in ("RESERVED", "UNKNOWN"):
            raise Hold("OUTCOME_UNKNOWN")
        if run["status"] == "SETTLED":
            raise Hold("ALREADY_SETTLED")
        if (
            run["status"] not in ("READY", "WAITING")
            or run["attempt_no"] >= 3
            or now_ms < run.get("retry_at", 0)
        ):
            raise Hold("RETRY_BLOCKED")
        # A changed prompt or setting must not evade an unresolved attempt.
        pending_key = "PENDING#" + digest(encoded([event_id, stage]))
        pending = self.store.get(pk, pending_key) or dict(pk=pk, sk=pending_key)
        if pending.get("active"):
            raise Hold("OUTCOME_UNKNOWN")
        pending.update(active=key)
        total = self.store.get("DAY#" + cost_day, "TOTAL") or dict(
            pk="DAY#" + cost_day,
            sk="TOTAL",
            spent_micro_usd=0,
            reserved_micro_usd=0,
            limit_micro_usd=self.limit_micro_usd,
        )
        if (
            total["limit_micro_usd"] != self.limit_micro_usd
            or total["reserved_micro_usd"] + total["spent_micro_usd"] + amount
            > self.limit_micro_usd
        ):
            raise Hold("BUDGET_BLOCKED")
        total["reserved_micro_usd"] += amount
        run.update(status="RESERVED", attempt_no=run["attempt_no"] + 1)
        ticket = Attempt(pk, key, run["attempt_no"])
        attempt = dict(
            pk=pk,
            sk=ticket.sk,
            event_id=event_id,
            stage=stage,
            route=asdict(route),
            request_hash=request_hash,
            cost_day=cost_day,
            reserved_at=now_ms,
            reserved_micro_usd=amount,
            status="RESERVED",
            simulated=True,
        )
        changes = [run, attempt, total, pending]
        if stage == "article":
            slots = self.store.get(pk, "DRAFTS") or dict(pk=pk, sk="DRAFTS", events=[])
            if event_id not in slots["events"]:
                if len(slots["events"]) >= 4:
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
    ) -> int | None:
        """UNKNOWN keeps the reservation. Only a confirmed no-charge failure may retry."""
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
        pending = self.store.get(ticket.pk, pending_key)
        if pending.get("active") != ticket.key:
            raise Hold("RESERVATION_CONFLICT")
        if outcome == "UNKNOWN":
            run["status"] = row["status"] = outcome
            self._commit(run, row)
            return None
        if outcome not in ("DONE", "CHARGED_FAILURE", "TEMPORARY_FAILURE", "STOPPED", "CANCELLED"):
            raise Hold("INVALID_OUTCOME")
        at = millis(now)
        if outcome in ("DONE", "CHARGED_FAILURE"):
            if (
                not isinstance(usage, Usage)
                or not all(type(n) is int and n >= 0 for n in asdict(usage).values())
                or usage.cache_read
                or usage.cache_write
            ):
                raise Hold("USAGE_UNKNOWN")
            actual = Route(**row["route"]).micros(usage.inputs, usage.outputs)
            row.update(usage=asdict(usage), output_hash=output_hash)
        else:
            if usage is not None:
                raise Hold("INVALID_OUTCOME")
            actual = 0
        total = self.store.get("DAY#" + row["cost_day"], "TOTAL")
        total["reserved_micro_usd"] -= row["reserved_micro_usd"]
        total["spent_micro_usd"] += actual
        row.update(
            status="SETTLED",
            outcome=outcome,
            finished_at=at,
            actual_micro_usd=actual,
            overrun_micro_usd=max(0, actual - row["reserved_micro_usd"]),
        )
        if outcome == "TEMPORARY_FAILURE" and ticket.number < 3:
            run.update(status="WAITING", retry_at=max((at // 900000 + 1) * 900000, retry_at))
        else:
            run.update(status="SETTLED" if outcome == "DONE" else "STOPPED")
        pending.pop("active")
        self._commit(run, row, total, pending)
        return actual

    def completed(self, day: date, event_id: str, stage: str, request_hash: str) -> dict:
        pk = "EDIT#" + day.isoformat()
        key = digest(encoded([event_id, stage, request_hash]))
        run = self.store.get(pk, "RUN#" + key)
        if run.get("status") != "SETTLED":
            raise Hold("OUTCOME_UNKNOWN")
        return self.store.get(pk, Attempt(pk, key, run["attempt_no"]).sk)

    def totals(self, day: date) -> tuple[int, int]:
        """Return (settled, unresolved reservations) attributed to one delivery date."""
        spent = pending = 0
        for row in self.store.query("EDIT#" + day.isoformat(), "TRY#"):
            if row["status"] == "SETTLED":
                spent += row["actual_micro_usd"]
            else:
                pending += row["reserved_micro_usd"]
        return spent, pending
