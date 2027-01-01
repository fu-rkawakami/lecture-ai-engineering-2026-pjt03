"""Offline, one-way cutover. No HTTP or scheduled entry point can attest history."""

from datetime import date, datetime, timedelta
from uuid import uuid4

from pjt03.adapters.dynamo import Store, pack
from pjt03.common.clock import JST, millis, utc
from pjt03.common.config import Hold, digest, encoded
from pjt03.daily import early, inbox
from pjt03.daily.harvest import Harvest, fetch
from pjt03.daily.policy import OWNER_STOP
from pjt03.daily.window import collection_window
from pjt03.operations import shared_io, shared_run
from pjt03.operations.owner_window import Window, extension_check, owner_send_deadline

PK = "PERIOD"
INBOX = "INBOX#cs.IR"
_LOCK = ("CONTROL", "PERIOD_LOCK")
_WRITE = object()


def marked(store):
    return "period" in getattr(getattr(store, "run", None), "marker", {})


def require(ok):
    if not ok:
        raise Hold("PERMISSION_CHANGED")


def fingerprint(value):
    return digest(encoded(value))


def _base(store):
    store.check()
    run = store.run
    ext = run.extension
    require(
        isinstance(run.base, Window)
        and ext
        and utc(OWNER_STOP) <= utc(run.clock.now()) < ext.extended_until
    )
    setup = run.base.get("SETUP", "READY")
    permit = run.base.get("CONTROL", "PERMISSION")
    copy = Store.get(store, "SETUP", "READY")
    control = Store.get(store, "CONTROL", "PERMISSION")
    require(
        all(
            type(r.get("expires_at")) is int and r["expires_at"] == ext.expires_at
            for r in (run.marker, setup, permit, copy, control)
        )
    )
    require(
        encoded(shared_run._rules(copy)) == encoded(shared_run._rules(setup))
        and encoded(copy_control(control)) == encoded(copy_control(permit))
    )
    return ext


def copy_control(row):
    return {k: v for k, v in row.items() if k != "revision"}


def _seal(state, version):
    return dict(pk=PK, sk=f"STEP#{version}", checksum=fingerprint(dict(state, revision=version)))


def _live(store, pk, sk):
    row = Store.get(store, pk, sk)
    require(
        type(row.get("expires_at")) is int
        and row.pop("expires_at") == store.expires
        and type(row.get("revision")) is int
    )
    return row


def state_for(store):
    ext = _base(store)
    require(marked(store))
    period = store.run.marker["period"]
    require(
        type(period) is dict
        and set(period) == {"id", "prepared", "first", "floor"}
        and type(period["prepared"]) is int
        and period["prepared"] <= millis(store.run.clock.now())
    )
    require(
        encoded(store.run.base.get(*_LOCK))
        == encoded(
            dict(
                pk=_LOCK[0],
                sk=_LOCK[1],
                revision=1,
                period=period,
                expires_at=ext.expires_at,
                session=ext.seal,
            )
        )
    )
    state = _live(store, PK, "STATE")
    rev = state["revision"]
    steps = {r["sk"]: r for r in Store.query(store, PK, "STEP#")}
    require(state.get("period") == period["id"] and rev > 0 and len(steps) == rev)
    history = ""
    for version in range(1, rev):
        step = steps.get(f"STEP#{version}")
        require(step is not None)
        history = fingerprint([history, step])
    require(
        state.get("history") == history
        and encoded(steps.get(f"STEP#{rev}"))
        == encoded(dict(_seal(state, rev), revision=1, expires_at=store.expires))
    )
    for key in state["created"]:
        if not key.startswith("INPUT#"):
            record(store, state, key)
    # Carry the verified head only in memory. Never adopt an intervening edit as history.
    state["_next_history"] = fingerprint([history, steps[f"STEP#{rev}"]])
    return state


def _save(store, state, *rows):
    previous = Store.get(store, PK, f"STEP#{state['revision']}")
    state["history"] = fingerprint([state["history"], previous])
    require(state["history"] == state.pop("_next_history"))
    store.commit(state, _seal(state, state["revision"] + 1), *rows, _period=_WRITE)


def _attest(store, state, key, **fields):
    require(key not in state["created"])
    row = dict(pk=PK, sk=key, period=state["period"], **fields)
    state["created"][key] = fingerprint(dict(row, revision=1))
    _save(store, state, row)


def record(store, state, key):
    row = _live(store, PK, key)
    require(row["revision"] == 1 and fingerprint(row) == state["created"].get(key))
    return row


def _unchanged(store, pk, sk):
    # Every legacy reservation writes its stop row, including the first use.
    # Capture absence as well as a revision before scanning for pending work.
    row = Store.get(store, pk, sk)
    check = dict(
        TableName=store.table,
        Key=pack(dict(pk=store.partition(pk), sk=sk)),
        ConditionExpression="attribute_not_exists(pk)",
    )
    if row:
        require(type(row.get("revision")) is int and row["revision"] > 0)
        check.update(
            ConditionExpression="#rev = :rev",
            ExpressionAttributeNames={"#rev": "revision"},
            ExpressionAttributeValues=pack({":rev": row["revision"]}),
        )
    return dict(ConditionCheck=check)


def prepare(run, *, first_day, idle, settled):
    """Caller must independently establish quiescence and settlement, including deleted rows."""
    store, clock, _ = shared_run.session(run)
    ext = _base(store)
    checks = [
        _unchanged(store, "PROBE_STOP", scope)
        for scope in ("openai", "dev_openai", "google", "dev_google")
    ]
    checks.append(_unchanged(store, INBOX, "STATE"))
    require(
        idle is True
        and settled is True
        and not marked(store)
        and type(first_day) is date
        and early.issue_date(clock.now(), "early") < first_day <= early.LAST.date()
    )
    require(
        not any(
            r.get("state") == "RUNNING"
            for pk in ("NIGHT", "SCHEDULED")
            for r in Store.query(store, pk, "")
        )
    )
    require(not Store.get(store, INBOX, "STATE").get("active"))
    require(not any(r.get("active") for r in Store.query(store, "PROBE_PENDING", "")))
    require(
        not any(
            r.get("reserved_micro_usd")
            for r in Store.query(
                store, "PROBE_DAY#" + str(run.clock.now().astimezone(JST).date()), ""
            )
        )
    )
    for offset in range((early.LAST.date() - early.START.date()).days + 1):
        pk = "PROBE#" + str(early.START.date() + timedelta(days=offset))
        require(
            not any(r.get("status") in ("RESERVED", "UNKNOWN") for r in Store.query(store, pk, ""))
        )
    period = dict(
        id=uuid4().hex,
        floor=run.marker["manual_now"],
        first=str(first_day),
        prepared=millis(run.clock.now()),
    )
    state = dict(pk=PK, sk="STATE", period=period["id"], created={}, watch={}, seen={}, history="")
    lock = dict(
        pk=_LOCK[0], sk=_LOCK[1], period=period, session=ext.seal, expires_at=ext.expires_at
    )
    run.base.commit(
        dict(run.marker, period=period),
        lock,
        *(
            dict(r, pk=store.partition(PK), expires_at=ext.expires_at)
            for r in (state, _seal(state, 1))
        ),
        active_grant=run.permit.grant,
        setup_revision=shared_run._revision(run),
        extra_checks=(extension_check(run.base, ext), *checks),
        _period=_WRITE,
    )
    return period


def _window(store, clock):
    window = collection_window(clock.now(), "early", False)
    day = str(window.end.date())
    require(store.run.marker["period"]["first"] <= day <= str(early.LAST.date()))
    return window, day


def _fresh(store, event, window, as_of):
    from pjt03.daily.calls import check_input

    story = event.lead
    lower = millis(datetime.fromisoformat(store.run.marker["period"]["floor"]))
    if not (
        len(event.stories) == 1
        and lower < story.published_at <= as_of <= millis(window.local)
        and story.published_at
        >= millis(window.end.replace(hour=7)) - early.intake_age(window.end.date())
    ):
        return False
    try:
        check_input(event, store.run.permit, window.local)
    except Hold:
        return False
    return True


def collect_only(run, inputs, *, retrieved_at):
    """Parse a supplied response once. retrieved_at is physical, as_of is the source snapshot."""
    store, clock, permit = shared_run.session(run)
    state = state_for(store)
    window, day = _window(store, clock)
    key = "INPUT#" + day
    require(
        key not in state["created"]
        and not window.resume_only
        and inputs.send is None
        and set(inputs.feeds) == {early.URL}
        and not inputs.documents
        and run.marker["period"]["prepared"] <= millis(retrieved_at) <= millis(run.clock.now())
    )
    require(
        not Store.get(store, INBOX, "RUN#" + window.day)
        and not Store.get(store, "NIGHT", day)
        and not any(Store.query(store, INBOX, "ITEM#" + window.day + "#"))
    )
    previous = Store.get(store, INBOX, "STATE")
    require(
        not previous.get("blocked")
        and not previous.get("active")
        and max(previous.get("next_allowed_at", 0), previous.get("retry_at", 0))
        <= millis(inputs.as_of)
    )
    with shared_io.isolated(store, clock, inputs):
        io = shared_io.rehearsal.get()
        io.check_material()
        until = int(io.new_material_deadline().timestamp())
        send_until = millis(io.send_deadline())
        require(send_until > millis(run.clock.now()))
        as_of = millis(inputs.as_of)
        response = digest(inputs.feeds[early.URL].payload)
        require(response not in state["seen"])
        events = fetch(inputs.as_of, start=window.start, end=window.end, purpose="early")
        rows = list(
            inbox._rows(
                [
                    e
                    for e in events
                    if _fresh(store, e, window, as_of) and e.event_id not in state["seen"]
                ],
                "early",
                millis(retrieved_at),
            )
        )
        state["seen"].update({row["event_id"]: day for row in rows})
        pages = [
            dict(
                pk=INBOX,
                sk=f"ITEM#{window.day}#{i:08d}",
                grant=permit.grant,
                items=rows[i : i + inbox.PAGE_ITEMS],
                expires_at=window.expires_ms // 1000,
            )
            for i in range(0, len(rows), inbox.PAGE_ITEMS)
        ]
        snapshot = dict(
            pk=INBOX,
            sk="RUN#" + window.day,
            day=window.day,
            grant=permit.grant,
            purpose="early",
            period=state["period"],
            status="DONE",
            held=events.held,
            count=len(rows),
            paper_ids=sorted(r["version"][:-2] for r in rows),
            snapshot_hash=fingerprint(rows),
            retrieved_at=millis(retrieved_at),
            as_of=as_of,
            response_hash=response,
            send_until=send_until,
            until=until,
        )
        state["seen"][response] = day
        state["created"][key] = fingerprint(snapshot)
        _save(store, state, snapshot, *pages)
    return manifest(run)


def _read(store, clock, state):
    window, day = _window(store, clock)
    snapshot = store.get(INBOX, "RUN#" + window.day)
    require(
        snapshot.get("revision") == 1
        and fingerprint(
            {k: v for k, v in snapshot.items() if k not in ("revision", "retention_until")}
        )
        == state["created"].get("INPUT#" + day)
    )
    require(snapshot["retrieved_at"] <= millis(store.run.clock.now()) < snapshot["until"] * 1000)
    pages = list(Store.query(store, INBOX, "ITEM#" + window.day + "#"))
    require(len(pages) == (snapshot["count"] + inbox.PAGE_ITEMS - 1) // inbox.PAGE_ITEMS)
    for i, page in enumerate(pages):
        require(
            page["sk"] == f"ITEM#{window.day}#{i * inbox.PAGE_ITEMS:08d}"
            and page.get("revision") == 1
            and page.get("sim_expires") == window.expires_ms // 1000
            and page.get("expires_at") == snapshot["until"]
        )
    require(Store.get(store, INBOX, snapshot["sk"]).get("expires_at") == snapshot["until"])
    try:
        events = inbox._resume(
            store, snapshot, store.run.permit.grant, window.local, window.start, window.end
        )
    except KeyError, TypeError, ValueError, inbox.HarvestError:
        raise Hold("PERMISSION_CHANGED") from None
    require(
        len(events) == snapshot["count"]
        and all(_fresh(store, e, window, snapshot["as_of"]) for e in events)
    )
    return day, snapshot, events


def _manifest(day, snapshot, events):
    return dict(
        day=day,
        snapshot_hash=snapshot["snapshot_hash"],
        response_hash=snapshot["response_hash"],
        send_until=snapshot["send_until"],
        retrieved_at=snapshot["retrieved_at"],
        as_of=snapshot["as_of"],
        papers={
            r["event_id"]: fingerprint(r)
            for r in inbox._rows(events, "early", snapshot["retrieved_at"])
        },
    )


def manifest(run):
    store, clock, _ = shared_run.session(run)
    return _manifest(*_read(store, clock, state_for(store)))


def approve_papers(run, *, approval, unique_across_ledgers):
    """Supply the reviewed manifest with papers narrowed to individually cleared event hashes."""
    store, clock, _ = shared_run.session(run)
    state = state_for(store)
    day, snapshot, events = _read(store, clock, state)
    expected = _manifest(day, snapshot, events)
    require(type(approval) is dict and "papers" in approval)
    papers = approval["papers"]
    require(
        unique_across_ledgers is True
        and type(papers) is dict
        and papers
        and papers.items() <= expected["papers"].items()
        and encoded(approval) == encoded(dict(expected, papers=papers))
    )
    for row in Store.query(store, INBOX, "RUN#"):
        if row["sk"] != snapshot["sk"]:
            require(
                not set(row.get("paper_ids", ())).intersection(
                    e.lead.version[:-2] for e in events if e.event_id in papers
                )
            )
    for offset in range((early.LAST.date() - early.START.date()).days + 1):
        pk = "PROBE#" + str(early.START.date() + timedelta(days=offset))
        require(not any(r.get("event_id") in papers for r in Store.query(store, pk, "TRY#")))
    for eid in papers:
        require(not Store.get(store, "NEWS", eid) and not Store.get(store, "REVIEW", eid))
    _attest(store, state, "PAPERS#" + day, unique_across_ledgers=True, **approval)


def approved(store, clock, state):
    day, snapshot, events = _read(store, clock, state)
    grant = record(store, state, "PAPERS#" + day)
    chosen = Harvest((e for e in events if e.event_id in grant["papers"]), events.held)
    require(
        chosen
        and encoded(grant)
        == encoded(
            dict(
                pk=PK,
                sk="PAPERS#" + day,
                period=state["period"],
                revision=1,
                unique_across_ledgers=True,
                **_manifest(day, snapshot, chosen),
            )
        )
    )
    return chosen


def start(run, *, period_id):
    store, clock, _ = shared_run.session(run)
    state = state_for(store)
    day = _window(store, clock)[1]
    require(period_id == state["period"])
    approved(store, clock, state)
    owner_send_deadline(run)
    require(millis(run.clock.now()) < record(store, state, "PAPERS#" + day)["send_until"])
    _attest(store, state, "START", first=day)
