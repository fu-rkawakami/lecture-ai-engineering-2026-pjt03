"""The operator can recover an empty issue once without replaying the scheduler."""

from datetime import timedelta

import pytest
from test_early_discovery import services
from test_early_harvest import fetch_early
from test_early_operations import isolated as isolated
from test_operations import env as env

from pjt03.common.clock import millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.daily import early
from pjt03.daily.export import early_development
from pjt03.daily.inbox import _rows, pk_for
from pjt03.operations.worker import execute


def test_empty_only_once(isolated, monkeypatch):
    store, clock = isolated
    calls, _, _ = services(isolated, monkeypatch)
    grant = store.get("SETUP", "READY")["grant"]
    key = "2026-12-16"
    data = list(_rows(fetch_early(), "early", millis(clock.now())))
    assert len(data) == 1
    clock.at = early.START.replace(day=17, hour=10)

    def invoke():
        return execute(store, clock, {"action": "recover_empty"}, lane="job")

    run = dict(
        pk=pk_for("early"), sk="RUN#" + key, grant=grant, count=0, status="DONE", paper_ids=[]
    )
    snap = dict(
        pk="EARLY_RECOVERY",
        sk=key,
        items=data,
        grant=grant,
        due="2026-12-18",
        snapshot_hash=digest(encoded(data)),
        expires_at=millis(clock.now() + timedelta(hours=10)) // 1000,
    )
    store.commit(run, snap)
    with pytest.raises(Hold, match="PERMISSION_DENIED"):
        invoke()
    snap.update(authorized=digest(encoded([grant, key, snap["due"], snap["snapshot_hash"], ""])))
    store.commit(snap)
    assert invoke()["papers_counts"] == {"DRAFT": 1}
    assert invoke() == {"state": "DUPLICATE"}
    assert calls.count("select") == calls.count("article") == 1
    assert store.get(run["pk"], run["sk"]) == run
    assert len(early_development(store)) == 1
    assert [r["state"] for r in store.query("NEWS", "")] == ["READY"]
    from test_operations import call

    assert not call(isolated, "v1/news")["items"]
    assert len(call(isolated, "admin/desk")["articles"]) == 1
