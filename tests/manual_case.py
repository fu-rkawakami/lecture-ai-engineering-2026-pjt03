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
