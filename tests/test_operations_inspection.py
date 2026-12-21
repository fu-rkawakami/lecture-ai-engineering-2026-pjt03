"""Operator exclusion sampling with a simulated feed, model and transaction store."""

import csv
import io
import json
from datetime import timedelta

import pytest
from test_early_harvest import ID, ir
from test_early_operations import isolated as isolated
from test_operations import call, mock_services, start, wake
from test_operations import env as env

from pjt03.adapters import models
from pjt03.daily import early
from pjt03.editorial.selection import Hold
from pjt03.reader.contract import ApiError


def inspect(env):
    return call(env, "admin/desk")["inspection"]


def submit(env, view, **fields):
    payload = dict(
        day=view["day"],
        id=view["item"]["id"],
        version=view["item"]["version"],
        mistaken=True,
        seconds=43,
    )
    call(env, "admin/inspection", {**payload, **fields})


def exclude(env, monkeypatch):
    calls = mock_services(
        env, monkeypatch, lambda at, **kw: ir(at=at, categories=("cs.IR", "cs.AI"), **kw)
    )
    result = dict(
        primary=None,
        related=[],
        topic=None,
        relation=None,
        strength="該当なし",
        reason="講義との接点が弱い",
        evidence=None,
        condition=None,
        deadline=None,
        deadline_evidence=None,
        nearest_topic=None,
        proximity="低",
    )

    def send(*args, **kwargs):
        calls.append("select")
        return models.WireReply(200, dict(text=json.dumps(result)))

    monkeypatch.setattr(models, "send_once", send)
    assert wake(env) == "DONE"
    return calls


def test_exclusion_from_feed(isolated, monkeypatch):
    store, clock = isolated
    assert inspect(isolated)["status"] == "waiting"
    calls = exclude(isolated, monkeypatch)
    view = inspect(isolated)
    assert view["status"] == "pending" and view["excluded"] == 1
    item = view["item"]
    assert item["priority"] and item["url"].startswith("https://arxiv.org/abs/" + ID)
    assert item["reason"] == "講義との接点が弱い"
    assert set(item) == {"id", "version", "priority", "url", "reason", "title"}
    for change in (dict(id="other"), dict(version=0), dict(day="2026-12-16")):
        with pytest.raises(Hold):
            submit(isolated, view, **change)
    for change in (
        dict(mistaken=1),
        dict(seconds=True),
        dict(seconds=7201),
        dict(seconds=-1),
        dict(version=True),
    ):
        with pytest.raises(ValueError):
            submit(isolated, view, **change)
    with pytest.raises(ApiError):
        call(isolated, "admin/inspection", {}, user="reader")
    assert not list(store.query("INSPECTION", ""))

    def row():
        report = call(isolated, "admin/early-report")
        assert item["title"] not in report["csv"] + report["markdown"]
        return next(csv.DictReader(io.StringIO(report["csv"])))

    before = row()
    assert before["除外点検済み"] == "0" and before["誤除外"] == before["除外点検秒数"] == ""
    submit(isolated, view)
    after = row()
    assert (
        after["除外点検済み"]
        == after["除外点検対象"]
        == after["誤除外"]
        == after["AI対象外"]
        == "1"
    )
    assert after["除外点検秒数"] == "43"
    with pytest.raises(Hold):
        submit(isolated, view, mistaken=False)
    done = inspect(isolated)
    assert done["status"] == "done" and done["result"] == dict(mistaken=True, seconds=43)
    assert done["totals"] == dict(targets=1, checked=1, mistaken=1, seconds=43)
    assert store.get("INSPECTION", view["day"])["expires_at"] == int(early.STOP.timestamp())
    assert not call(isolated, "admin/desk")["articles"]
    assert calls == ["rss", "select"]


def test_backlog_survives_day_change(isolated, monkeypatch):
    _, clock = isolated
    exclude(isolated, monkeypatch)
    clock.at = (clock.at + timedelta(days=1)).replace(hour=15, minute=59, second=59)
    view = inspect(isolated)
    assert view["status"] == "pending"
    clock.advance(1)
    later = inspect(isolated)
    assert later["status"] == "waiting" and later["item"] is None
    assert later["entries"] == [dict(day=view["day"], item=view["item"], result=None)]
    submit(isolated, later["entries"][0])
    done = inspect(isolated)
    assert done["entries"][0]["result"] == dict(mistaken=True, seconds=43)
    assert done["totals"] == dict(targets=1, checked=1, mistaken=1, seconds=43)
    with pytest.raises(Hold):
        submit(isolated, view)


def test_last_evening_stops_at_the_last_issue(isolated, monkeypatch):
    _, clock = isolated
    exclude(isolated, monkeypatch)
    clock.at = early.LAST.replace(hour=16, minute=0)
    view = inspect(isolated)
    assert view["day"] == "2026-12-27" and view["status"] == "waiting"
    assert view["item"] is None and view["totals"]["targets"] == 1
    submit(isolated, view["entries"][0])
    assert inspect(isolated)["totals"]["checked"] == 1
    clock.at = early.STOP
    with pytest.raises(ApiError):
        inspect(isolated)
    with pytest.raises(ApiError):
        submit(isolated, view["entries"][0])


def test_no_exclusions(env, monkeypatch):
    start(env)
    mock_services(env, monkeypatch)
    assert wake(env) == "DONE"
    assert inspect(env)["status"] == "empty"


def test_not_truncated_and_only_applies_to_this_grant(env):
    from hashlib import sha256

    start(env)
    store, _ = env
    day = inspect(env)["day"]
    grant = store.get("SETUP", "READY")["grant"]

    def review(key, **overrides):
        fields = dict(
            pk="REVIEW",
            sk=key,
            day=day,
            grant=grant,
            title="架空記事",
            version="2612.90001v1",
            state="EXCLUDED",
            reason="NOT_RELEVANT",
            selection=dict(strength="該当なし", proximity="低", reason="対象外の理由"),
        )
        store.commit({**fields, **overrides})

    for i in range(101):
        review(str(i))
    review("x", state="HELD", reason="MODEL_TIMEOUT", selection=None)
    review("y", state="DEFERRED", reason="DRAFT_LIMIT")
    review("y2", state="DEFERRED", reason="OTHER")
    store.commit(dict(pk="REVIEW", sk="unknown"))
    review("z1", ai_category=True)
    review("z2", selection=dict(strength="該当なし", proximity="中", reason="論点に近い"))
    review("z3", grant="unrelated", ai_category=True)
    assert inspect(env)["status"] == "waiting"
    store.commit(dict(pk="NIGHT", sk=day, grant=grant, state="PARTIAL"))
    desk = call(env, "admin/desk")
    assert desk["review_count"] == 106 and len(desk["reviews"]) == 100
    view = desk["inspection"]
    assert view["excluded"] == 103 and view["deferred"] == 1
    winner = min(["z1", "z2"], key=lambda k: sha256(f"{day}|{k}".encode()).hexdigest())
    assert view["item"]["id"] == winner
    submit(env, view, mistaken=False, seconds=0)
    assert inspect(env)["result"] == dict(mistaken=False, seconds=0)


def test_race_with_revision_change(isolated, monkeypatch):
    from pjt03.adapters.dynamo import Conflict, Store
    from pjt03.daily.retention import expire

    store, clock = isolated
    exclude(isolated, monkeypatch)
    view = inspect(isolated)
    original = Store.commit

    def concurrent(self, *rows, **kwargs):
        if any(r["pk"] == "INSPECTION" for r in rows):
            original(self, self.get("REVIEW", view["item"]["id"]))
        return original(self, *rows, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Store, "commit", concurrent)
        with pytest.raises(Conflict):
            submit(isolated, view)
    assert not store.get("INSPECTION", view["day"])
    submit(isolated, inspect(isolated))
    expire(store, clock.now(), revoke=True)
    assert not store.get("INSPECTION", view["day"])


def test_backlog_by_day_matches_report_and_expiry(isolated, monkeypatch):
    store, clock = isolated
    exclude(isolated, monkeypatch)
    first = inspect(isolated)["entries"][0]
    initial = store.get("REVIEW", first["item"]["id"])
    deadline = int(clock.at.timestamp()) + 2 * 86400
    day2 = "2026-12-18"
    next_row = {k: v for k, v in initial.items() if k != "revision"}
    store.commit(dict(next_row, day=day2, sk="second", expires_at=deadline))
    store.commit(dict(pk="NIGHT", sk=day2, grant=initial["grant"], state="PARTIAL"))
    assert inspect(isolated)["entries"] == [first]
    clock.advance(86400)
    second, old = inspect(isolated)["entries"]
    assert old == first and second["day"] == day2
    with pytest.raises(Hold):
        submit(isolated, first, day=day2)
    submit(isolated, second, mistaken=False)
    assert store.get("INSPECTION", day2)["expires_at"] == deadline
    assert store.get("REVIEW", "second")["expires_at"] == deadline
    submit(isolated, first)
    assert inspect(isolated)["totals"] == dict(targets=2, checked=2, mistaken=1, seconds=86)
    clock.advance(86400)
    view = inspect(isolated)
    assert len(view["entries"]) == view["totals"]["targets"] == view["totals"]["checked"] == 1
    assert view["entries"][0]["day"] == first["day"]
    assert call(isolated, "admin/desk")["review_count"] == 1
    report = call(isolated, "admin/early-report")
    assert list(csv.DictReader(io.StringIO(report["csv"])))[1]["除外点検対象"] == "0"


def test_hidden_or_expired_target_cannot_be_scored(isolated, monkeypatch):
    store, clock = isolated
    exclude(isolated, monkeypatch)
    view = inspect(isolated)
    row = store.get("REVIEW", view["item"]["id"])
    store.commit(dict(row, expires_at=int(clock.at.timestamp()) + 1))
    view = inspect(isolated)
    clock.advance(1)
    assert not inspect(isolated)["entries"]
    with pytest.raises(Hold):
        submit(isolated, view)


def test_selection_warning_only_on_failure_or_overdue(isolated):
    store, clock = isolated
    start_view = inspect(isolated)
    assert start_view["selection_alert"] is None
    clock.at = early.START.replace(day=17, hour=6, minute=45)
    assert inspect(isolated)["selection_alert"] == "overdue"
    grant = store.get("SETUP", "READY")["grant"]
    store.commit(dict(pk="NIGHT", sk=start_view["day"], grant=grant, state="FAILED"))
    assert inspect(isolated)["selection_alert"] == "failed"


def test_checked_event_stays_pinned_or_disappears_with_its_record(isolated, monkeypatch):
    store, _ = isolated
    exclude(isolated, monkeypatch)
    view = inspect(isolated)
    submit(isolated, view)
    selected = store.get("REVIEW", view["item"]["id"])
    extra = {k: v for k, v in selected.items() if k not in ("revision", "inspected_at")}
    store.commit(dict(extra, sk="another"))
    assert inspect(isolated)["entries"][0]["item"]["id"] == selected["sk"]
    store.commit(dict(selected, state="DRAFT"))
    updated = inspect(isolated)
    assert not updated["entries"]
    assert updated["totals"] == dict(targets=0, checked=0, mistaken=0, seconds=0)
    report = call(isolated, "admin/early-report")
    row = next(csv.DictReader(io.StringIO(report["csv"])))
    assert row["除外点検済み"] == row["除外点検対象"] == "0"
    with pytest.raises(Hold):
        submit(isolated, view, id="another", version=1)
