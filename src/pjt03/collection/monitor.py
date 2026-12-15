"""F01 operator check. Only scheduling and status rows may be read here."""

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta

from pjt03.adapters.dynamo import Row, Store
from pjt03.common.clock import JST, OBSERVE_START, OBSERVE_THROUGH, millis, slot_id, utc
from pjt03.common.config import ConfigError, Source


def observation_slots(source: Source) -> tuple[datetime, ...]:
    first = OBSERVE_START.date()
    return tuple(
        datetime.combine(first + timedelta(days=i), time(hour), JST).astimezone(UTC)
        for i in range((OBSERVE_THROUGH.date() - first).days + 1)
        for hour in sorted(source.hours_jst)
        if first + timedelta(days=i) < OBSERVE_THROUGH.date() or hour <= OBSERVE_THROUGH.hour
    )


@dataclass(frozen=True, repr=False)
class Observation:
    """Status rows shared by the monitor and report. No article data or writes."""

    source: Source
    slots: tuple[datetime, ...]
    state: Row
    runs: dict[str, Row]
    gaps: dict[str, Row]

    @classmethod
    def read(cls, store: Store, source: Source) -> Observation:
        if store.settings.purpose != "observe":
            raise ConfigError("PURPOSE_DENIED")
        pk = f"SRC#{source.source_id}"

        def by_slot(prefix: str) -> dict[str, Row]:
            return {r["sk"].removeprefix(prefix): r for r in store.query(pk, prefix)}

        return cls(
            source,
            observation_slots(source),
            store.get(pk, "STATE"),
            by_slot("RUN#"),
            by_slot("GAP#"),
        )

    def summary(self, active_since: datetime, now: datetime) -> dict:
        past = [ts for ts in self.slots if ts <= now]
        due = [slot_id(ts) for ts in past if ts >= active_since]
        statuses = {key: run["status"] for key, run in self.runs.items()}
        unstarted = sum(key not in statuses for key in due)
        failed = sum(statuses.get(key) in ("MISSED", "FAILED") for key in due)
        done = sum(statuses.get(key) == "DONE" for key in due)
        pending = len(due) - unstarted - failed - done
        # An open gap outside the current schedule must still prevent a complete report.
        gaps = sum(row["status"] == "OPEN" for row in self.gaps.values())
        if not self.source.permitted(millis(now), now.astimezone(JST).date()):
            result = "SOURCE_DISABLED"
        elif self.state.get("blocked"):
            result = "BLOCKED"
        elif not due:
            result = "NOT_YET_ACTIVE" if past else "NOT_DUE"
        elif (
            unstarted or failed or pending or gaps or self.state.get("last_success_slot") != due[-1]
        ):
            result = "CHECK"
        else:
            result = "OK"
        return dict(
            source_id=self.source.source_id,
            status=result,
            expected_slot=due[-1] if due else None,
            last_success_slot=self.state.get("last_success_slot"),
            last_success_at=self.state.get("last_success_at"),
            before_activation=len(past) - len(due),
            due=len(due),
            done=done,
            unstarted=unstarted,
            missed=failed,
            pending=pending,
            open_gaps=gaps,
        )


def check_observation(store: Store, source: Source, activated_at: datetime, now: datetime) -> dict:
    """Read-only check at the time of invocation. An unstarted slot is not zero news."""
    if store.settings.purpose != "observe":
        raise ConfigError("PURPOSE_DENIED")
    now = utc(now)
    active_since = utc(activated_at)
    return Observation.read(store, source).summary(active_since, now)
