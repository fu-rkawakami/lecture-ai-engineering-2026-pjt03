"""F01 operator check. Only scheduling and status rows may be read here."""

from datetime import UTC, datetime, time, timedelta

from pjt03.adapters.dynamo import Store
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


def check_observation(store: Store, source: Source, activated_at: datetime, now: datetime) -> dict:
    """Read-only check at the time of invocation. An unstarted slot is not zero news."""
    if store.settings.purpose != "observe":
        raise ConfigError("PURPOSE_DENIED")
    now = utc(now)
    active_since = utc(activated_at)
    past = [ts for ts in observation_slots(source) if ts <= now]
    due = [slot_id(ts) for ts in past if ts >= active_since]
    pk = f"SRC#{source.source_id}"
    state = store.get(pk, "STATE")
    records = {row["sk"][4:]: row["status"] for row in store.query(pk, "RUN#")}
    unstarted = sum(key not in records for key in due)
    failed = sum(records.get(key) in ("MISSED", "FAILED") for key in due)
    done = sum(records.get(key) == "DONE" for key in due)
    pending = len(due) - unstarted - failed - done
    gaps = sum(row["status"] == "OPEN" for row in store.query(pk, "GAP#"))
    if not source.permitted(millis(now), now.astimezone(JST).date()):
        result = "SOURCE_DISABLED"
    elif state.get("blocked"):
        result = "BLOCKED"
    elif not due:
        result = "NOT_YET_ACTIVE" if past else "NOT_DUE"
    elif unstarted or failed or pending or gaps or state.get("last_success_slot") != due[-1]:
        result = "CHECK"
    else:
        result = "OK"
    return dict(
        source_id=source.source_id,
        status=result,
        expected_slot=due[-1] if due else None,
        last_success_slot=state.get("last_success_slot"),
        last_success_at=state.get("last_success_at"),
        before_activation=len(past) - len(due),
        due=len(due),
        done=done,
        unstarted=unstarted,
        missed=failed,
        pending=pending,
        open_gaps=gaps,
    )
