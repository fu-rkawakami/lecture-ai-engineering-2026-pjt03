"""One fixture day. Never follow the external announcement or call a model."""

import json

import pytest
from test_discovery_briefs import _case
from test_discovery_pipeline import DATA, RELEASE
from test_early_discovery import services
from test_early_operations import isolated as isolated
from test_operations import call, wake
from test_operations import env as env

from pjt03.adapters import models
from pjt03.common.config import encoded
from pjt03.daily import early
from pjt03.discovery.briefs import CURVE, grant_id

DAY = "2026-12-17"
URL = "https://mistral.ai/news/fiction-orchid/"
CHANGE = "Added a document import option"


def arrange(isolated, monkeypatch, *, note=CHANGE, grant=True, lab="Mistral", second=False):
    store, clock = isolated
    calls, get, _ = services(isolated, monkeypatch, empty=True)
    setup = store.get("SETUP", "READY")
    rule = next(iter(_case()[2]["record_grants"].values()))
    rule.update(issued_at=1, until=setup["until"], updates=["a document import option"])
    if grant:
        setup["record_grants"] = {grant_id(setup, rule): rule}
        store.commit(setup)
    row = dict(
        RELEASE,
        lab=lab,
        model="Orchid 1.1",
        source=URL,
        note=note,
        day="2026-12-15",
        date="Dec 2026",
    )
    data = dict(
        DATA,
        releases=[row],
        url=rule["provider_url"],
        license=rule["license"],
        data_through="2026-12-16",
    )
    if second:
        data["releases"].append(
            dict(
                row,
                lab="Meta",
                id="fixture-violet",
                model="Violet 2.2",
                source="https://research.meta.ai/blog/fiction-violet/",
            )
        )
    old = get.side_effect
    get.side_effect = lambda url, *a, **kw: encoded(data) if url == CURVE else old(url, *a, **kw)
    return calls, get


@pytest.mark.parametrize(
    "stop",
    ["none", "unapproved", "revoked", "changed", "invalid", "wrong_issue", "evidence", "pair"],
)
def test_daily_update(isolated, monkeypatch, stop):
    store, clock = isolated
    calls, get = arrange(isolated, monkeypatch, second=stop == "pair")
    from test_editorial import unanimous

    brief = dict(
        title="公開記録にOrchid 1.1の文書取り込み機能を記載",
        summary="Orchid 1.1は文書を取り込めると一覧に記載された。",
        explanation="入力方法が変わる場合、同じ評価例で比べたい。",
        focus="形式によって取り込み結果が変わるかを確認する。",
        discussion="どのような文書を比較に使いますか？",
    )
    old = models.send_once

    def inspect(route, prompt, data, *a, **kw):
        body = json.loads(data)
        response = old(route, prompt, data, *a, **kw)
        if calls[-1] == "article":
            assert "短報" in prompt and "450〜600" not in prompt
            assert CHANGE in str(body["source_data"]["facts"])
            if stop == "pair":
                name = body["source_data"]["title"]
                brief.update(
                    title=f"公開記録に{name}の文書取り込み機能を記載",
                    summary=f"{name}は文書を取り込めると一覧に記載された。",
                )
            response.body["text"] = json.dumps(
                brief if stop != "invalid" else dict(brief, detail="余分な本文")
            )
        if calls[-1] == "check":
            response.body["text"] = json.dumps(
                dict(unanimous(brief, [0, 1]), reference=body["reference"])
            )
        return response

    monkeypatch.setattr(models, "send_once", inspect)
    assert wake(isolated) == "WAITING"
    assert store.get("CACHE", "BRIEFS#" + DAY)
    assert CHANGE not in str(call(isolated, "admin/discovery"))
    clock.advance(900)
    assert wake(isolated) == "WAITING"
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    assert not call(isolated, "v1/news")["items"]
    assert get.call_count == 3
    if stop == "pair":
        assert calls.count("article") == calls.count("check") == 2
        assert len(call(isolated, "admin/desk")["articles"]) == 2
        return
    assert calls.count("article") == 1
    if stop == "invalid":
        assert "check" not in calls
        assert not call(isolated, "admin/desk")["articles"]
        return
    (draft,) = call(isolated, "admin/desk")["articles"]
    if stop == "unapproved":
        clock.at = early.START.replace(day=17, hour=7)
        wake(isolated)
        assert not call(isolated, "v1/news")["items"]
        return
    call(
        isolated,
        "admin/decision",
        dict(
            id=draft["id"],
            version=draft["version"],
            action="approve_both",
            confirmed=True,
            reason="確認済み",
        ),
    )
    clock.at = early.START.replace(day=17, hour=7)
    if stop in ("wrong_issue", "evidence"):
        from pjt03.common.config import Hold
        from pjt03.daily.desk import ISSUE, Desk
        from pjt03.operations.runtime import active

        desk = Desk(store, clock, active(store, clock.now()))
        row = store.get("NEWS", draft["id"])
        if stop == "evidence":
            row["evidence"]["facts"].append("tampered")
            assert not desk._usable(row)
        else:
            row.update(state="PUBLISHED", listed="2026-12-18")
            with pytest.raises(Hold):
                desk._commit(row)
            with pytest.raises(Hold):
                desk._commit(dict(pk=ISSUE, sk=DAY, ids=[row["sk"]]), row)
        assert store.get("NEWS", draft["id"])["state"] == "APPROVED"
        return
    if stop in ("revoked", "changed"):
        if stop == "revoked":
            binding = store.get("SETUP", "READY")
            binding["record_grants"].clear()
            store.commit(binding)
        else:
            cache = store.get("CACHE", "BRIEFS#" + DAY)
            next(iter(cache["rows"].values()))["note"] += " new claim"
            store.commit(cache)
        wake(isolated)
        assert not call(isolated, "v1/news")["items"]
        return
    assert wake(isolated) == "PUBLISHED"
    (item,) = call(isolated, "v1/news")["items"]
    assert "CC BY 4.0" in str(item)
    clock.advance(900)
    wake(isolated)
    assert not store.get("CACHE", "BRIEFS#" + DAY)
    assert not store.get("NEWS", draft["id"])["evidence"]["facts"]
    assert call(isolated, "v1/news")["items"] == [item]
    binding = store.get("SETUP", "READY")
    binding["record_grants"].clear()
    store.commit(binding)
    assert not call(isolated, "v1/news")["items"]


@pytest.mark.parametrize(
    "problem", ["wrong_lab", "no_grant", "negation", "price", "unknown", "revocation", "tamper"]
)
def test_default_closed(isolated, monkeypatch, problem):
    store, clock = isolated
    note = {
        "negation": "Not yet. " + CHANGE,
        "price": "Added a document import option at $1",
        "unknown": "Added a new feature",
    }.get(problem, CHANGE)
    calls, get = arrange(
        isolated,
        monkeypatch,
        grant=problem != "no_grant",
        note=note,
        lab="Meta" if problem == "wrong_lab" else "Mistral",
    )
    assert wake(isolated) == "WAITING"
    cache = store.get("CACHE", "BRIEFS#" + DAY)
    if problem == "revocation":
        assert cache
        binding = store.get("SETUP", "READY")
        binding["record_grants"].clear()
        store.commit(binding)
    elif problem == "tamper":
        next(iter(cache["rows"].values()))["note"] += " new claim"
        store.commit(cache)
    else:
        assert not cache
    clock.advance(900)
    wake(isolated)
    clock.at = early.START.replace(hour=18, minute=3)
    wake(isolated)
    assert not set(calls).intersection({"select", "article", "check", "question"})
    assert get.call_count == 3
    assert not call(isolated, "admin/desk")["articles"]


def test_prior_publications_without_rights(isolated):
    from types import SimpleNamespace

    from pjt03.discovery.publishers import publication_key
    from pjt03.operations.discovery import _prior_publications

    store, _ = isolated
    permit = SimpleNamespace(grant="old", purpose="early")
    store.commit(dict(pk="NEWS", sk="legacy", item=dict(url=URL), release={}, grant=permit.grant))
    assert publication_key(URL) in _prior_publications(store, permit)
