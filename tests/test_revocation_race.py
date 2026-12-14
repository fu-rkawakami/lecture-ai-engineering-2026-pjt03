"""Revocation after validation and immediately before a page write. Offline only."""

from test_daily_guards import job as job
from test_preflight_boundaries import initialized

from pjt03.daily.jobs import tick
from pjt03.daily.retention import expire
from pjt03.editorial.selection import Hold


def test_revoke_between_validation_and_transaction(job, monkeypatch):
    args, calls, _, _ = job
    store, clock, _ = args
    initialized(args)
    original = type(store).commit
    revoked = []

    def intercept(self, *rows, **kwargs):
        if not revoked and any(row.get("sk", "").startswith("ITEM#") for row in rows):
            binding = store.get("SETUP", "READY")
            binding["revoked"] = True
            original(store, binding)
            revoked.append(expire(store, clock.now(), revoke=True))
        return original(self, *rows, **kwargs)

    monkeypatch.setattr(type(store), "commit", intercept)
    try:
        tick(*args)
    except Hold:
        pass
    assert revoked == [0]
    assert calls[0] == "feed"
    saved = sum(len(page["items"]) for page in store.query("INBOX#cs.CL", "ITEM#"))
    assert (saved, calls.count("model")) == (0, 0)


def test_revoke_after_model_budget_reserved(job, monkeypatch):
    from pjt03.daily.calls import Budget

    args, calls, _, _ = job
    store, clock, _ = args
    initialized(args)
    reserve = Budget.reserve

    def revoke(self, *args, **kwargs):
        ticket = reserve(self, *args, **kwargs)
        binding = store.get("SETUP", "READY")
        binding["revoked"] = True
        store.commit(binding)
        expire(store, clock.now(), revoke=True)
        return ticket

    monkeypatch.setattr(Budget, "reserve", revoke)
    try:
        tick(*args)
    except Hold:
        pass
    assert calls == ["feed"]
