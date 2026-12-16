"""Offline operator to night-job contracts. No secrets or network."""

from datetime import timedelta
from unittest.mock import Mock

import pytest
from test_discovery_pipeline import CURVE, DATA, FEED, MODELS, UNTIL, URL, XML, reply
from test_operations import EVENING, MORNING, call, mock_services, registration, worker
from test_operations import env as env

from pjt03.adapters.models import WireReply
from pjt03.common.config import Hold, encoded
from pjt03.operations import discovery
from pjt03.reader.contract import ApiError


def setup(env, monkeypatch):
    from pjt03.adapters import models

    real_decode = models.decode_reply
    mock_services(env, monkeypatch)
    fake_decode = models.decode_reply
    monkeypatch.setattr(
        models,
        "decode_reply",
        lambda route, res: (real_decode if "output" in res.body else fake_decode)(route, res),
    )
    get = Mock(
        side_effect=lambda url, allowed, **kw: (
            XML if url == FEED else encoded(DATA if url == CURVE else MODELS)
        )
    )
    search = Mock(return_value=WireReply(200, reply()))
    monkeypatch.setattr(discovery, "safe_get", get)
    monkeypatch.setattr(discovery, "send_search", search)
    config = dict(
        routes=["durability", "hf_hub", "web_search"],
        policy_id="example-v1",
        until=UNTIL,
        min_interval_s=300,
        metadata=True,
        search_bounds_verified=True,
    )
    call(env, "admin/setup", dict(registration(), discovery=config))
    assert not call(env, "admin/discovery")["enabled"]
    call(env, "admin/control", dict(revision=1, enabled=True))
    return get, search


def run(env, lane="job"):
    return worker.execute(*env, dict(scheduled_at=env[1].now().isoformat()), lane=lane)["state"]


def proposal(view):
    return dict(
        day=view["day"],
        ids=[i["id"] for i in view["items"] if i["url"] == URL and i["reviewable"]],
        official=URL,
        feed=FEED,
        issuer="Example",
        product="Rain",
        release="1.0",
        date="2027-02-07",
        change="release",
        basis="https://lab.example.org/license",
        interval=300,
        confirmed=True,
    )


def test_merge_and_verify(env, monkeypatch):
    store, clock = env
    get, search = setup(env, monkeypatch)
    assert run(env) == "DONE"
    view = call(env, "admin/discovery")
    assert view["can_register"]
    assert [r["status"] for r in view["routes"]] == ["DONE"] * 4, view["routes"]
    assert get.call_count == 3 and search.call_count == 2
    data = proposal(view)
    assert len(data["ids"]) == 2
    for patch in [
        dict(ids=[]),
        dict(ids=["bad"]),
        dict(interval=True),
        dict(confirmed=False),
        dict(day="2027-02-07"),
        dict(official="https://x.com/news"),
        dict(feed="https://arxiv.org/rss"),
        dict(feed="http://localhost/"),
    ]:
        with pytest.raises(Hold):
            call(env, "admin/discovery/primary", dict(data, **patch))
    call(env, "admin/discovery/primary", data)
    with pytest.raises(Hold):
        call(env, "admin/discovery/primary", data)
    assert get.call_count == 3
    assert (
        sum(i["reason"] == "AWAITING_VERIFICATION" for i in call(env, "admin/discovery")["items"])
        == 2
    )
    clock.at += timedelta(minutes=15)
    run(env)
    assert get.call_count == 4 and search.call_count == 2
    after = call(env, "admin/discovery")
    news = [i for i in after["items"] if i["url"] == URL]
    assert len(news) == 1 and news[0]["verified"], news
    assert news[0]["routes"] == ["durability", "web_search"]
    assert not store.get("NEWS", news[0]["id"])
    assert b"Official fact" not in encoded(store.get(discovery.BOARD, view["day"]))
    assert b"Official fact" not in encoded(store.get("EVIDENCE#" + view["day"], news[0]["id"]))
    clock.at += timedelta(minutes=15)
    run(env)
    assert get.call_count == 4 and search.call_count == 2
    clock.at = MORNING - timedelta(minutes=15)
    assert not call(env, "admin/discovery")["items"]
    with pytest.raises(Hold):
        call(env, "admin/discovery/primary", data)


def test_revocation_and_authorization(env, monkeypatch):
    get, search = setup(env, monkeypatch)
    run(env)
    with pytest.raises(ApiError):
        call(env, "admin/discovery", user="other")
    call(env, "admin/discovery/primary", proposal(call(env, "admin/discovery")))
    call(env, "admin/control", dict(revision=3, enabled=False))
    env[1].at += timedelta(minutes=15)
    assert run(env) == "DISABLED"
    assert not call(env, "admin/discovery")["enabled"]
    assert get.call_count == 3 and search.call_count == 2


def test_separate_lanes(env, monkeypatch):
    get, search = setup(env, monkeypatch)
    assert run(env, "morning") == "REJECTED"
    assert run(env, "morning") == "REJECTED"
    assert run(env) == "DONE"
    env[1].at = MORNING
    assert run(env) == "REJECTED"
    assert run(env, "morning") == "NO_PUBLICATION"
    assert get.call_count == 3 and search.call_count == 2


def test_hard_disabled(monkeypatch):
    monkeypatch.setenv("CHECK_ONLY", "true")
    monkeypatch.setenv("LIVE_ENABLED", "true")
    monkeypatch.setattr(worker, "client", lambda *a: pytest.fail("created client"))
    for handler in (worker.job, worker.morning):
        assert handler({"scheduled_at": EVENING.isoformat()}, None) == {"state": "DISABLED"}


def test_unconfigured_and_invalid(env):
    assert not call(env, "admin/discovery")["enabled"]
    with pytest.raises(Hold):
        call(
            env,
            "admin/setup",
            dict(
                registration(),
                discovery=dict(
                    routes=["web_search"],
                    policy_id="trial",
                    until=UNTIL,
                    min_interval_s=30,
                    metadata=True,
                    search_bounds_verified=False,
                ),
            ),
        )
    assert not env[0].get("SETUP", "READY")


def test_another_registration_during_official_fetch(env, monkeypatch):
    get, search = setup(env, monkeypatch)
    run(env)
    view = call(env, "admin/discovery")
    first = proposal(view)
    other = next(i["id"] for i in view["items"] if i["reviewable"] and i["id"] not in first["ids"])
    call(env, "admin/discovery/primary", first)

    def fetch(url, allowed, **kwargs):
        assert url == FEED
        call(env, "admin/discovery/primary", dict(first, ids=[other], official=URL + "-new"))
        return XML

    get.side_effect = fetch
    env[1].at += timedelta(minutes=15)
    assert run(env) == "DONE"
    rows = call(env, "admin/discovery")["items"]
    assert any(i["verified"] and i["url"] == URL for i in rows)
    assert any(i["id"] == other and i["reason"] == "AWAITING_VERIFICATION" for i in rows)
    assert get.call_count == 4 and search.call_count == 2


def test_old_unattributed_charge_prevents_new_search(env, monkeypatch):
    _, search = setup(env, monkeypatch)
    env[0].commit(
        dict(
            pk="PROBE_DAY#2027-02-07",
            sk="TOTAL",
            spent_micro_usd=1,
            reserved_micro_usd=0,
            limit_micro_usd=1000000,
        )
    )
    run(env)
    report = call(env, "admin/discovery")
    assert report["routes"][-1]["reason"] == "BUDGET_BLOCKED"
    search.assert_not_called()


def test_repeated_inventory_does_not_repeat_paid_search(env, monkeypatch):
    get, search = setup(env, monkeypatch)
    run(env)
    store, clock = env
    row = store.get(discovery.BOARD, "2027-02-08")
    row["refresh_papers"] = True
    store.commit(row)
    from pjt03.daily.desk import Desk

    desk = Desk(store, clock, discovery.runtime.active(store, clock.now()))
    clock.at += timedelta(minutes=30)
    discovery.discover(desk, MORNING.date(), lambda: ())
    assert get.call_count == 3 and search.call_count == 2
