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


@pytest.mark.parametrize("which", ["select", "article", "partial", "expired"])
def test_comparison_uses_only_held_inputs_and_never_queues(isolated, monkeypatch, which):
    import json

    from pjt03.adapters import models
    from pjt03.editorial import paper_pilot as pilot

    store, clock = isolated
    calls, _, _ = services(isolated, monkeypatch)
    grant = store.get("SETUP", "READY")["grant"]
    key = "2026-12-16"
    data = list(_rows(fetch_early(), "early", millis(clock.now())))
    clock.at = early.START.replace(day=17, hour=10)
    day = "2026-12-18"
    sha = digest(encoded(data))
    store.commit(
        dict(
            pk=pk_for("early"), sk="RUN#" + key, grant=grant, count=0, status="DONE", paper_ids=[]
        ),
        dict(
            pk="EARLY_RECOVERY",
            sk=key,
            items=data,
            grant=grant,
            due=day,
            snapshot_hash=sha,
            expires_at=millis(clock.now() + timedelta(hours=10)) // 1000,
            authorized=digest(encoded([grant, key, day, sha, ""])),
        ),
    )
    decode = models.decode_reply
    template = pilot.instruction

    def old(route, reply):
        text, usage = decode(route, reply)
        raw = json.loads(text)
        if which in ("select", "partial") and "strength" in raw:
            raw["reason"] = "URL https://example.invalid を記載した架空の理由"
        if which in ("article", "expired") and "summary" in raw:
            raw["summary"] += "出典のない記述を追加した。"
        return json.dumps(raw, ensure_ascii=False), usage

    with monkeypatch.context() as m:
        m.setattr(models, "decode_reply", old)
        m.setattr(
            pilot,
            "instruction",
            lambda stage, **kw: template(stage, **kw) + ("旧指示" if stage == which else ""),
        )
        first = execute(store, clock, dict(action="recover_empty"), lane="job")
    assert first["papers_counts"] == {"HELD": 1}
    previous = store.get("RECOVERY_RUN", key)
    body = dict(action="compare_prompts", receipt_hash=digest(encoded(previous)))
    calls.clear()
    with pytest.raises(Hold):
        execute(store, clock, dict(body, receipt_hash="stale"), lane="job")
    with pytest.raises(ValueError):
        execute(store, clock, dict(body, source="other"), lane="job")
    with monkeypatch.context() as m:
        m.setattr(clock, "at", clock.at.replace(hour=15))
        with pytest.raises(Hold, match="WINDOW_CLOSED"):
            execute(store, clock, body, lane="job")
    if which == "partial":
        from pjt03.operations import comparison

        def timeout(*args):
            raise comparison.Pause("TIME_SLICE")

        monkeypatch.setattr(comparison, "_evaluate", timeout)
        assert execute(store, clock, body, lane="job") == dict(state="PARTIAL", count=0)
        assert store.get("PROMPT_COMPARISON", day)["reason"] == "TIME_SLICE"
        assert execute(store, clock, body, lane="job") == dict(state="DUPLICATE")
        assert not calls
        return
    if which == "expired":
        for cached in store.query("CACHE", ""):
            cached["expires_at"] = millis(clock.now()) // 1000
            store.commit(cached)
        execute(store, clock, body, lane="job")
        assert not calls
        assert store.get("PROMPT_COMPARISON", day)["results"][0]["reason"] == "RECOVERY_UNAVAILABLE"
        return
    assert execute(store, clock, body, lane="job") == dict(state="DONE", count=1)
    assert execute(store, clock, body, lane="job") == dict(state="DUPLICATE")
    assert store.get("RECOVERY_RUN", key) == previous
    assert not list(store.query("NEWS", ""))
    result = store.get("PROMPT_COMPARISON", day)["results"][0]
    assert result["state"] == ("RELATED" if which == "select" else "VERIFIED"), result
    assert calls == (["select"] if which == "select" else ["article", "check"])
    attempts = list(store.query("PROBE#" + day, "TRY#"))
    assert sum(bool(a.get("comparison")) for a in attempts) == len(calls)
    assert store.get("PROBE_DAY#2026-12-17", "TOTAL")["spent_micro_usd"] == sum(
        a["actual_micro_usd"] for a in attempts
    )
