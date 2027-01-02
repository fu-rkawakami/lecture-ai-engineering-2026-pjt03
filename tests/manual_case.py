"""Build the owner's manual run on the synthetic ledger. Nothing is ever sent."""

from datetime import timedelta

import pytest

from pjt03.common.clock import JST
from pjt03.daily.policy import OWNER_POLICY
from pjt03.operations import manual, shared_io, shared_run
from pjt03.operations.owner_window import Window, prepare

RUN = "b" * 32
ROUTES = dict(
    routes=["durability"],
    metadata=True,
    policy_id="test",
    until=None,
    min_interval_s=3600,
    search_bounds_verified=False,
)


def permission(base, **changes):
    data = dict(base.get("CONTROL", "PERMISSION")["data"], **changes)
    data.pop("expires_at")
    return dict(
        dict(data, policy_id=OWNER_POLICY, limit_micro_usd=3_500_000, google_paid=False), **changes
    )


def begin(
    env, monkeypatch, *, run_id=RUN, day=None, replace=None, routes=ROUTES, bulletins=(), setup=None
):
    """Prepare, start and resume a run, as the operator procedure does."""
    base, clock = env
    monkeypatch.setenv("MANUAL_ENABLED", "true")
    win = Window(base, run_id)
    prepare(
        win, clock, "owner", permit_data=permission(base), routes=routes, bulletins=list(bulletins)
    )
    if bulletins:
        clock.at += timedelta(seconds=1)  # A run only reads what was registered before it began.
    if setup is not None:
        row = win.get("SETUP", "READY")
        setup(row)
        win.commit(row)
    shared_run.start(
        win, clock, "owner", day=day or clock.now().astimezone(JST).date(), replace=replace
    )
    manual.switch(win, clock, "owner", run_id, enabled=True)
    return current(env)


def current(env):
    return manual.current(*env, "owner")


def pin(env, monkeypatch, run, *, run_id=None):
    """Move a run to the pinned ledger, as the operator would, and resume it.

    With `run_id`, the current row then names another run on that same ledger. No operation does
    this yet, but nothing may mistake the one ID for the other.
    """
    base, clock = env
    ledger = run.marker["run_id"]
    manual.switch(base, clock, "owner", ledger, enabled=False)
    monkeypatch.setenv("EDITORIAL_LEDGER_ID", ledger)
    run = shared_run.pin(base, clock, "owner", ledger, run.marker["revision"])
    if run_id:
        base.commit(dict(run.marker, run_id=run_id))
    manual.switch(base, clock, "owner", run_id or ledger, enabled=True)
    return current(env)


def inputs(run, **changes):
    """A batch the owner allows to send. Model calls are replaced before the transport."""
    real = run.clock.now()
    return shared_io.Inputs(
        **dict(
            dict(
                as_of=shared_run.session(run)[1].now(),
                until=real + timedelta(days=60),
                send_until=real + timedelta(days=60),
                send=lambda *a: pytest.fail("unexpected transport"),
            ),
            **changes,
        )
    )


def add_to_issue(store, row):
    """Name one more published article in the issue of its day, as the morning would have."""
    issue = store.get("ISSUE", row["listed"])
    issue["ids"].append(row["sk"])
    issue["seals"].append(row["seal"])
    assert row["rank"] == len(issue["ids"])
    store.commit(issue)
