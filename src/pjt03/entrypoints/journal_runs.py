"""Real Scheduler timing for the owner sandbox. No article or identity in receipts."""

from datetime import date, datetime, timedelta

from pjt03.adapters.dynamo import Conflict, Store
from pjt03.common.clock import JST, millis, slot_id
from pjt03.daily.desk import minute
from pjt03.entrypoints.journal import DAYS, STOP, EditionStore, Sandbox, run

PK = "SCHEDULED"
FIRST_DAY = date(2026, 12, 16)
SLOTS = {"prepare": (18, (0, 15)), "publish": (7, (0, 5, 10))}


def slots(day):
    for phase, (hour, minutes) in SLOTS.items():
        on = day - timedelta(days=int(phase == "prepare"))
        for m in minutes:
            yield phase, minute(on, hour, m)


def _key(day, at):
    return f"{day.isoformat()}#{slot_id(at)}"


def execute(client, event, clock):
    if set(event) != {"scheduled_at", "phase"}:
        raise ValueError
    phase = event["phase"]
    scheduled = datetime.fromisoformat(event["scheduled_at"])
    if scheduled.utcoffset() is None:
        raise ValueError
    scheduled = scheduled.astimezone(JST)
    start = clock.now().astimezone(JST)
    day = scheduled.date() + timedelta(days=int(phase == "prepare"))
    if (phase, scheduled) not in slots(day) or not timedelta() <= start - scheduled < timedelta(
        minutes=3
    ):
        raise ValueError
    if not FIRST_DAY <= day < STOP.date() or start >= STOP:
        return dict(state="DISABLED")
    store = Store(client, Sandbox())
    sk = _key(day, scheduled)
    old = store.get(PK, sk)
    if old:
        return dict(state=old["state"], duplicate=True)
    receipt = dict(
        pk=PK, sk=sk, slot=millis(scheduled), phase=phase, started=millis(start), state="RUNNING"
    )
    try:
        store.commit(receipt)
    except Conflict:
        other = store.get(PK, sk)
        if not other:
            raise
        return dict(state=other["state"], duplicate=True)
    try:
        result = run(client, day, phase, scheduled=True)
        edition = EditionStore(client, day)
        nights = [edition.get("NIGHT", d.isoformat()) for d in DAYS]
        owned = not edition.get("MANUAL", "TOUCHED") and all(
            n.get("scheduled") is True and n.get("state") == "DONE" for n in nights
        )
        if phase == "publish":
            pointer = store.get("PUBLIC", "LATEST")
            owned = (
                owned and pointer.get("day") == day.isoformat() and pointer.get("scheduled") is True
            )
        receipt.update(
            state=result["state"],
            scheduled_only=owned,
            received=sum(n.get("received", 0) for n in nights),
            published=result.get("count", 0),
        )
    except Exception:
        receipt.update(state="FAILED", finished=millis(clock.now()))
        store.commit(receipt)
        raise
    receipt["finished"] = millis(clock.now())
    store.commit(receipt)
    return result


def summary(store, now):
    """List each expected invocation; never turn an absent or late day into a success."""
    today = now.astimezone(JST)
    day = FIRST_DAY
    days = []
    while day < STOP.date() and minute(day - timedelta(days=1), 18) <= today:
        rows = {r["sk"]: r for r in store.query(PK, day.isoformat() + "#")}
        deadline = minute(day, 7, 15)
        results = []
        ready = published = None
        mixed = False
        for phase, slot in slots(day):
            if slot > today:
                continue
            row = rows.get(_key(day, slot), {})
            state = row.get(
                "state", "MISSING" if today >= slot + timedelta(minutes=3) else "PENDING"
            )
            start, end = row.get("started"), row.get("finished")
            if state == "RUNNING" and today >= slot + timedelta(minutes=4):
                state = "INCOMPLETE"
            info = dict(slot=slot.strftime("%H:%M"), state=state)
            if start is not None:
                info["delay_ms"] = start - millis(slot)
            if start is not None and end is not None:
                info["duration_ms"] = end - start
            results.append(info)
            if state not in ("READY", "PUBLISHED"):
                continue
            if (
                row.get("phase") != phase
                or row.get("slot") != millis(slot)
                or type(start) is not int
                or type(end) is not int
                or not millis(slot) <= start <= end <= min(millis(today), millis(deadline))
            ):
                continue
            if row.get("scheduled_only") is not True:
                mixed = True
                continue
            if phase == "prepare" and state == "READY" and row.get("received", 0) > 0:
                ready = ready or end
            if (
                phase == "publish"
                and state == "PUBLISHED"
                and ready
                and ready <= start
                and row.get("published") == 4
            ):
                published = published or end
        status = (
            "PENDING" if today < deadline else "MIXED" if mixed else "OK" if published else "FAILED"
        )
        days.append(dict(day=day.isoformat(), status=status, slots=results))
        day += timedelta(days=1)
    return dict(
        mode="owner_synthetic",
        days=days,
        completed=sum(d["status"] == "OK" for d in days),
        due=sum(d["status"] != "PENDING" for d in days),
    )
