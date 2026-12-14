"""The only writer of source leases and retry counters."""

import re
from dataclasses import dataclass
from uuid import uuid4

from pjt03.adapters.dynamo import Conflict, Row, Store
from pjt03.common.clock import Clock, millis
from pjt03.common.result import Result
from pjt03.run_control.policy import (
    LEASE_MS,
    MAX_ATTEMPTS,
    TERMINAL,
    Failure,
    can_retry,
    next_tick,
)


class LeaseLost(Exception):
    pass


@dataclass
class Job:
    store: Store
    clock: Clock
    state: Row
    run: Row
    owner: str

    @property
    def slot(self) -> str:
        return self.run["sk"].removeprefix("RUN#")

    @property
    def pk(self) -> str:
        return f"JOB#{self.source_id}#{self.slot}"

    @property
    def source_id(self) -> str:
        return self.state["pk"].removeprefix("SRC#")

    @property
    def attempt(self) -> int:
        return self.run.get("attempt_no", 0)

    def now(self) -> int:
        return millis(self.clock.now())

    def result(self, reason: str | None = None) -> Result:
        info = self.run
        return Result(
            self.source_id,
            self.slot,
            info["status"],
            reason or info.get("reason", "OK"),
            dict(info.get("counts", {})),
            self.attempt,
            info.get("resume_count", 0),
        )

    @classmethod
    def acquire(
        cls, store: Store, clock: Clock, source_id: str, slot: str, initial: Row
    ) -> Job | Result:
        pk = f"SRC#{source_id}"
        state = store.get(pk, "STATE") or dict(pk=pk, sk="STATE", blocked=False)
        if "retired_at" in state:
            return Result(source_id, slot, "BLOCKED", "WINDOW_CLOSED")
        requested = store.get(pk, f"RUN#{slot}")
        if requested.get("status") in TERMINAL:
            reason = "ALREADY_DONE" if requested["status"] == "DONE" else None
            return cls(store, clock, state, requested, "").result(reason)
        active = state.get("active_slot")
        if (active and active > slot) or state.get("latest_slot", "") > slot:
            return Result(source_id, slot, "SKIPPED", "WINDOW_CLOSED")
        if state.get("blocked"):
            return Result(source_id, slot, "BLOCKED", state.get("blocked_reason", "FETCH_REFUSED"))
        # Finish the previous staged batch before opening a newer slot.
        key = active or slot
        run = requested if key == slot else store.get(pk, f"RUN#{key}")
        now = millis(clock.now())
        if active and (not run or run["status"] in TERMINAL):
            return Result(source_id, key, "BLOCKED", "STORE_CONFLICT")
        if run:
            existing = cls(store, clock, state, run, "")
            if run.get("owner") and now < run["lease_until"]:
                return existing.result("LEASE_BUSY")
            # Nothing is in flight in READY/WAITING. Once expired the caller only
            # closes the slot, preserving its recorded versions and retry limit.
            expired_idle = run["status"] in {"READY", "WAITING"} and now >= run["end_at"]
            if not expired_idle and any(
                run[k] != initial[k]
                for k in ("config_hash", "code_rev", "source_hash", "dependency_hash")
            ):
                return existing.result("REVISION_MISMATCH")
            if (
                run["status"] in {"READY", "WAITING"}
                and now < run["end_at"]
                and now < max(run.get("retry_at", 0), state.get("next_allowed_at", 0))
            ):
                return existing.result("TOO_EARLY")
            run["resume_count"] += 1
        else:
            # No RUN is created for a missed wake-up. A later 304 cannot verify
            # that interval, so request a full snapshot on the next scheduled GET.
            expected = state.get("next_expected_at")
            if expected is not None and initial["slot_at"] > expected:
                state.setdefault("unobserved_since", expected)
            state["next_expected_at"] = initial["next_slot_at"]
            run = dict(
                pk=pk,
                sk=f"RUN#{key}",
                status="READY",
                started_at=now,
                attempt_no=0,
                resume_count=0,
                **initial,
            )
        owner = uuid4().hex
        run.update(owner=owner, lease_until=now + LEASE_MS)
        state.update(active_slot=key, latest_slot=key)
        store.commit(run, state)
        return cls(store, clock, state, run, owner)

    def assert_owner(self) -> int:
        now = self.now()
        if self.run.get("owner") != self.owner or now >= self.run["lease_until"]:
            raise LeaseLost()
        return now

    def save(self, *rows: Row, release: bool = False) -> None:
        now = self.assert_owner()
        if release:
            self.run.pop("owner")
            self.run.pop("lease_until")
        self.store.commit(self.run, *rows, guard=(self.owner, now))

    def pause(self, reason: str) -> Result:
        self.run["reason"] = reason
        self.save(release=True)
        return self.result()

    def finish(self, status: str, reason: str, *rows: Row) -> Result:
        self.run.update(status=status, reason=reason, completed_at=self.now())
        if self.state.get("active_slot") != self.slot:
            raise LeaseLost()
        if status in {"MISSED", "FAILED"}:
            self.state.setdefault("unobserved_since", self.run["slot_at"])
        if self.run.get("block_after_finish"):
            self.state.update(blocked=True, blocked_reason=self.run["block_after_finish"])
        self.state.pop("active_slot")
        self.save(self.state, *rows, release=True)
        return self.result()

    def reserve(self, interval_ms: int) -> Row | Result:
        now = self.assert_owner()
        if self.run["status"] not in {"READY", "WAITING"}:
            raise ValueError("invalid transition")
        if now >= self.run["end_at"]:
            return self.finish("MISSED", "WINDOW_CLOSED")
        if self.attempt >= MAX_ATTEMPTS:
            return self.finish("FAILED", "RETRY_LIMIT")
        if now < max(self.run.get("retry_at", 0), self.state.get("next_allowed_at", 0)):
            return self.pause("TOO_EARLY")
        if self.attempt and not can_retry(
            now, interval_ms, self.run["next_slot_at"], self.run["end_at"]
        ):
            self.run.update(status="WAITING", retry_at=self.run["end_at"])
            return self.pause("TOO_EARLY")
        self.run.update(status="CALLING", attempt_no=self.attempt + 1)
        self.run.pop("retry_at", None)
        self.state["next_allowed_at"] = now + interval_ms
        attempt = dict(pk=self.pk, sk=f"TRY#{self.attempt}", status="RESERVED", reserved_at=now)
        self.save(self.state, attempt)
        return attempt

    def fail(self, attempt: Row, failure: Failure, wait_until: int = 0) -> Result:
        now = self.assert_owner()
        self.state["next_allowed_at"] = max(wait_until, self.state["next_allowed_at"])
        if failure.block:
            self.state.update(blocked=True, blocked_reason=failure.reason)
        if failure.reason == "INVALID_FEED":
            self.state["force_unconditional"] = True
        self.run["cause"] = failure.cause
        attempt.update(
            status="UNKNOWN" if failure.unknown else "SETTLED",
            reason=failure.reason,
            finished_at=now,
        )
        if not failure.temporary or self.attempt >= MAX_ATTEMPTS:
            return self.finish(
                "FAILED", "RETRY_LIMIT" if failure.temporary else failure.reason, attempt
            )
        if now >= self.run["end_at"]:
            return self.finish("MISSED", "WINDOW_CLOSED", attempt)
        self.run.update(
            status="WAITING",
            reason=failure.reason,
            retry_at=next_tick(now, self.state["next_allowed_at"]),
        )
        self.save(self.state, attempt, release=True)
        return self.result()


def close_expired(
    store: Store, clock: Clock, source_id: str, slot: str, *, reason: str, evidence_id: str
) -> bool:
    """Operator-only reconciliation for an unrecoverable slot. Never a scheduled action."""
    if reason not in ("RECOVERY_UNAVAILABLE", "REVISION_REVIEWED") or not re.fullmatch(
        r"[A-Za-z0-9_-]{1,80}", evidence_id
    ):
        raise ValueError("INVALID_AUDIT")
    pk = f"SRC#{source_id}"
    state = store.get(pk, "STATE")
    run = store.get(pk, f"RUN#{slot}")
    if (
        run.get("status") == "MISSED"
        and run.get("evidence_id") == evidence_id
        and run.get("close_reason") == reason
    ):
        return False
    now = millis(clock.now())
    if (
        state.get("active_slot") != slot
        or not run
        or run.get("status") not in {"READY", "WAITING", "CALLING", "STAGED"}
        or now < max(run["end_at"], run.get("lease_until", 0))
        or state.get("retired_at")
    ):
        raise Conflict()
    rows = []
    if run["status"] in ("CALLING", "STAGED"):
        if reason != "RECOVERY_UNAVAILABLE":
            raise Conflict()
        trial = store.get(f"JOB#{source_id}#{slot}", f"TRY#{run['attempt_no']}")
        if trial.get("status") == "RESERVED":
            trial.update(status="UNKNOWN", reason="OUTCOME_UNKNOWN", finished_at=now)
            rows.append(trial)
        elif trial.get("status") not in ("SETTLED", "UNKNOWN"):
            raise Conflict()
    run.update(
        closed_from=run["status"],
        status="MISSED",
        reason="OPERATOR_CLOSED",
        close_reason=reason,
        evidence_id=evidence_id,
        completed_at=now,
    )
    run.pop("owner", None)
    run.pop("lease_until", None)
    state.pop("active_slot")
    if run.get("block_after_finish"):
        state.update(blocked=True, blocked_reason=run["block_after_finish"])
    state.setdefault("unobserved_since", run["slot_at"])
    state["force_unconditional"] = True
    gap = dict(
        pk=pk,
        sk="GAP#" + slot,
        from_at=run["slot_at"],
        to_at=run["end_at"],
        reason="OPERATOR_CLOSED",
        status="OPEN",
    )
    store.commit(run, state, gap, *rows)
    return True
