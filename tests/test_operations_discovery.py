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
    assert run(env) == "WAITING"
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
    assert run(env) == "WAITING"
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
    assert run(env) == "WAITING"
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


def test_draft_proposal_validation(env, monkeypatch):
    from pjt03.adapters import models

    setup(env, monkeypatch)
    sent = []
    orig_send = models.send_once

    def spy_send(route, instruction, data, max_outputs, *, api_key):
        sent.append(data)
        return orig_send(route, instruction, data, max_outputs, api_key=api_key)

    monkeypatch.setattr(models, "send_once", spy_send)
    assert run(env) == "WAITING"
    view = call(env, "admin/discovery")
    data = proposal(view)
    for patch in [
        dict(draft=True),
        dict(draft=True, draft_basis=""),
        dict(draft=True, draft_basis="not-a-url"),
        dict(draft=True, draft_basis="http://localhost/"),
        dict(draft=True, draft_basis=None),
        dict(draft=True, draft_basis=True),
        dict(draft=False, draft_basis="https://lab.example.org/license"),
        dict(draft="true", draft_basis="https://lab.example.org/license"),
        dict(draft="false", draft_basis="https://lab.example.org/license"),
        dict(draft=True, draft_basis="https://lab.example.org/license", confirmed=False),
    ]:
        with pytest.raises(Hold):
            call(env, "admin/discovery/primary", dict(data, **patch))
    assert not any(
        i["reason"] == "AWAITING_VERIFICATION" for i in call(env, "admin/discovery")["items"]
    )
    assert not sent


def test_preapproved_draft_blocked_when_primary_approvals_removed(env, monkeypatch):
    from pjt03.adapters import models

    store, clock = env
    setup(env, monkeypatch)
    sent = []
    orig_send = models.send_once

    def spy_send(route, instruction, data, max_outputs, *, api_key):
        sent.append(data)
        return orig_send(route, instruction, data, max_outputs, api_key=api_key)

    monkeypatch.setattr(models, "send_once", spy_send)
    assert run(env) == "WAITING"
    view = call(env, "admin/discovery")
    call(
        env,
        "admin/discovery/primary",
        dict(proposal(view), draft=True, draft_basis="https://lab.example.org/license"),
    )
    ready = store.get("SETUP", "READY")
    assert "primary_approvals" in ready
    ready.pop("primary_approvals")
    store.commit(ready)
    clock.at += timedelta(hours=1)
    run(env)
    assert len(sent) == 4
    assert all("release" not in item for item in store.query("NEWS", ""))


def prepare_release(env, monkeypatch):
    import json

    from pjt03.daily import quality
    from pjt03.editorial.selection import ROOT

    store, clock = env
    get, search = setup(env, monkeypatch)
    assert run(env) == "WAITING"
    view = call(env, "admin/discovery")
    data = dict(proposal(view), feed="", draft=True, draft_basis="https://lab.example.org/terms")
    call(env, "admin/discovery/primary", data)
    assert get.call_count == 3
    sample = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_text())[0]
    facts = sample["facts"]
    get.side_effect = None
    get.return_value = (
        '<article><h1>Rain 1.0</h1><time datetime="2027-02-07T05:00:00Z"></time>'
        + "".join(f"<p>{line}</p>" for line in facts)
        + "</article>"
    ).encode()
    clock.at += timedelta(hours=1)
    assert run(env) == "DONE"
    assert search.call_count == 2 and get.call_count == 4
    item = next(i for i in call(env, "admin/discovery")["items"] if i["url"] == URL)
    assert item["reason"] == "DRAFT_REVIEW", item
    draft = next(i for i in call(env, "admin/desk")["articles"] if i["id"] == item["id"])

    assert draft["release_granted"]
    profile = store.get("NEWS", draft["id"])["judge_profile"]
    assert profile == quality.profile(release=True) != quality.profile()
    assert not draft["editable"] and draft["facts"] == facts
    assert not call(env, "v1/news")["items"]
    return dict(
        id=draft["id"],
        version=draft["version"],
        action="approve_both",
        confirmed=True,
        reason="照合済み",
    )


def revoke_product(env):
    store, _ = env
    binding = store.get("SETUP", "READY")
    binding["release_grants"] = {}
    store.commit(binding)


def test_product_end_to_end(env, monkeypatch):
    store, clock = env
    decision = prepare_release(env, monkeypatch)
    clock.at = MORNING - timedelta(minutes=15)
    call(env, "admin/decision", decision)
    clock.at = MORNING
    assert run(env, "morning") == "PUBLISHED"
    path = "v1/news/" + decision["id"]
    detail = call(env, path, user="reader")
    listing = call(env, "v1/news", user="reader")
    assert detail["article"]["news_kind"] == "product"
    assert detail["article"] in listing["items"]
    assert listing["today_count"] == len(listing["items"])
    assert URL.encode() in encoded(detail)
    assert "facts" not in detail and "solution" not in detail
    assert detail["question"]
    clock.at += timedelta(minutes=15)
    assert run(env, "morning") == "OK"
    assert not store.get("NEWS", decision["id"])["evidence"]["facts"]
    assert call(env, path, user="reader")["article"] == detail["article"]
    revoke_product(env)
    assert not call(env, "v1/news")["items"]
    with pytest.raises((Hold, ApiError)):
        call(env, path, user="reader")


@pytest.mark.parametrize("when", ["approval", "publication", "late"])
def test_product_permission_fence(env, monkeypatch, when):
    decision = prepare_release(env, monkeypatch)
    if when == "publication":
        call(env, "admin/decision", decision)
        revoke_product(env)
    else:
        if when == "late":
            env[1].at = MORNING - timedelta(minutes=15) + timedelta(milliseconds=1)
        else:
            revoke_product(env)
        with pytest.raises(Hold):
            call(env, "admin/decision", decision)
    env[1].at = MORNING
    assert run(env, "morning") == "NO_PUBLICATION"


def test_withdrawal_is_atomic_and_clears_evidence(env, monkeypatch):
    store, clock = env
    decision = prepare_release(env, monkeypatch)
    data = dict(id=decision["id"], version=decision["version"])
    with pytest.raises(ApiError):
        call(env, "admin/release/revoke", data, user="reader")
    with pytest.raises(Hold):
        call(env, "admin/release/revoke", dict(data, version=8))
    call(env, "admin/decision", decision)
    clock.at = MORNING
    assert run(env, "morning") == "PUBLISHED"
    article = next(a for a in call(env, "admin/desk")["articles"] if a.get("release_granted"))
    assert article["id"] == data["id"]
    withdrawal = dict(data, version=article["version"])
    call(env, "admin/release/revoke", withdrawal)
    with pytest.raises(Hold):
        call(env, "admin/release/revoke", withdrawal)
    with pytest.raises(Hold):
        call(
            env,
            "admin/release/revoke",
            dict(data, version=store.get("NEWS", data["id"])["revision"]),
        )
    assert not store.get("NEWS", data["id"])["evidence"]["facts"]
    assert not store.get("SETUP", "READY")["release_grants"]
    assert not call(env, "v1/news")["items"]
    assert all(a["id"] != data["id"] for a in call(env, "admin/desk")["articles"])
