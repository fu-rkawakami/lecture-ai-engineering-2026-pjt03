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


def arrange(
    isolated, monkeypatch, *, note=CHANGE, grant=True, lab="Mistral", second=False, family=None
):
    store, clock = isolated
    calls, get, _ = services(isolated, monkeypatch, empty=True)
    setup = store.get("SETUP", "READY")
    rule = next(iter(_case()[2]["record_grants"].values()))
    rule.update(
        issued_at=1,
        until=setup["until"],
        updates=["a document import option", "an image input option"],
    )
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
    if family:
        row.update(model="Orchid 5 Nano", id="fixture-nano")
        data["releases"].append(dict(row, id="fixture-flash", model="Orchid 5 Flash"))
        family(data["releases"])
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
            confirmed_article_format="legacy",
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


@pytest.mark.parametrize(
    "case",
    [
        "publish",
        "changed",
        "omitted",
        "exhausted",
        "third",
        "overlap",
        "title_missing",
        "extra",
        "suffix",
    ],
)
def test_one_announcement(isolated, monkeypatch, case):
    from test_editorial import unanimous

    from pjt03.operations.discovery import BOARD
    from pjt03.run_control.costs import Usage

    store, clock = isolated

    def family(rows):
        if case == "third":
            rows.append(dict(rows[0], id="fixture-pro", model="Orchid 5 Pro"))
        if case == "overlap":
            rows[0]["model"] = "Orchid 5"

    calls, get = arrange(isolated, monkeypatch, family=family)
    original = models.send_once
    decode = models.decode_reply
    draft = {}

    def reply(route, prompt, data, limit, **kwargs):
        body = json.loads(data)
        response = original(route, prompt, data, limit, **kwargs)
        if calls[-1] == "article":
            src = body["source_data"]
            assert len(src["facts"]) == (4 if case == "third" else 3)
            for name in src["title"].split(" / "):
                assert f"{name} — {CHANGE}" in src["facts"]
            if case == "exhausted":
                response.body["limit"] = limit
            names = "Orchid 5 Flash" if case in ("omitted", "overlap") else src["title"]
            draft.update(
                title="公開記録に"
                + {
                    "title_missing": "Orchid 5",
                    "extra": src["title"] + "とOrchid 5 Pro",
                    "suffix": src["title"] + " Pro",
                }.get(case, src["title"])
                + "の文書取り込み機能を記載",
                summary=f"{names}は文書を取り込めると一覧に記載された。",
                explanation="入力方法が変わる場合、同じ評価例で比べたい。",
                focus="形式によって取り込み結果が変わるかを確認する。",
                discussion="どのような文書を比較に使いますか？",
            )
            response.body["text"] = json.dumps(draft)
        if calls[-1] == "check":
            response.body["text"] = json.dumps(
                dict(
                    unanimous(draft, list(range(4 if case == "third" else 3))),
                    reference=body["reference"],
                )
            )
        return response

    def read(route, response):
        if cap := response.body.get("limit"):
            return "", Usage(976, 0, cap, 0, 0)
        return decode(route, response)

    monkeypatch.setattr(models, "send_once", reply)
    monkeypatch.setattr(models, "decode_reply", read)
    assert wake(isolated) == "WAITING"
    cache = store.get("CACHE", "BRIEFS#" + DAY)
    assert len(cache["rows"]) == 1
    clock.advance(900)
    wake(isolated)
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    assert get.call_count == 3
    assert calls.count("select") == calls.count("article") == 1
    items = call(isolated, "admin/desk")["articles"]
    if case in ("omitted", "exhausted", "overlap", "title_missing", "extra", "suffix"):
        assert not items and "check" not in calls
        if case == "exhausted":
            board = store.get(BOARD, DAY)
            (request,) = board["record_drafts"].values()
            assert request["generation_reason"] == "ARTICLE_OUTPUT_LIMIT"
            assert "原稿生成の出力上限" in str(call(isolated, "admin/discovery"))
            assert "check_origin" not in str(board["view"]["items"])
        return
    assert calls.count("check") == 1
    (item,) = items
    assert not call(isolated, "v1/news")["items"]
    call(
        isolated,
        "admin/decision",
        dict(
            id=item["id"],
            version=item["version"],
            action="approve_both",
            confirmed=True,
            confirmed_article_format="legacy",
            reason="一括確認済み",
        ),
    )
    if case == "changed":
        next(iter(cache["rows"].values()))["companions"][0]["note"] += " new claim"
        store.commit(cache)
    clock.at = early.START.replace(day=17, hour=7)
    wake(isolated)
    articles = call(isolated, "v1/news")["items"]
    if case == "changed":
        assert not articles
        return
    (article,) = articles
    assert "fixture-flash" in str(article) and "fixture-nano" in str(article)
    if case == "third":
        assert "fixture-pro" in str(article)
    clock.advance(900)
    wake(isolated)
    assert not store.get("CACHE", "BRIEFS#" + DAY)
    assert articles == call(isolated, "v1/news")["items"]
    binding = store.get("SETUP", "READY")
    binding["record_grants"].clear()
    store.commit(binding)
    assert not call(isolated, "v1/news")["items"]


@pytest.mark.parametrize(
    "bad",
    [
        {"lab": "Meta"},
        {"day": "2026-12-16"},
        {"model": "Orchid 6 Flash"},
        {"model": "Fiction 5 Flash"},
        {"model": "ORCHID 5 Nano"},
        {"note": "Added an unapproved feature"},
        {"note": "Adds an image input option."},
        {"sourcing": "secondary"},
        {"source": URL.rstrip("/")},
    ],
)
def test_no_partial_family(isolated, monkeypatch, bad):
    store, clock = isolated
    calls, get = arrange(isolated, monkeypatch, family=lambda rows: rows[1].update(bad))
    wake(isolated)
    assert not store.get("CACHE", "BRIEFS#" + DAY)
    clock.advance(900)
    wake(isolated)
    clock.at = early.START.replace(hour=18, minute=3)
    wake(isolated)
    assert not set(calls).intersection({"select", "article", "check", "question"})
    assert get.call_count == 3


def test_family_version_covers_every_model_and_is_order_independent(isolated, monkeypatch):
    from datetime import date
    from types import SimpleNamespace

    from pjt03.common.clock import millis
    from pjt03.discovery.board import token
    from pjt03.discovery.parsers import durability
    from pjt03.discovery.pipeline import reference
    from pjt03.operations.record_updates import snapshot

    store, clock = isolated
    _, get = arrange(isolated, monkeypatch, family=lambda rows: None)
    setup = store.get("SETUP", "READY")
    data = json.loads(get(CURVE))
    desk = SimpleNamespace(now=clock.now, permit=SimpleNamespace(excluded=set()))

    def build():
        hits = durability(data)[1]
        batch = SimpleNamespace(
            results=[
                SimpleNamespace(
                    route="durability", status="DONE", observed_at=millis(clock.now()), items=hits
                )
            ]
        )
        board = {
            "view": {
                "items": [
                    dict(id=token(reference(h)), reason="EVIDENCE_REQUIRED", verified=False)
                    for h in hits
                ]
            }
        }
        snapshot(desk, date.fromisoformat(DAY), setup, board, batch, data)
        return board.get("record_versions", {})

    original = build()
    assert len(original) == 1
    data["releases"].reverse()
    assert build() == original
    data["releases"][1]["note"] = "Adds a document import option"
    assert build() and build() != original
    data["releases"] += [
        dict(data["releases"][0], id=f"fixture-{c}", model=f"Orchid 5 {c}") for c in "ABCDEFGHI"
    ]
    assert not build()


@pytest.mark.parametrize(
    "case,expected",
    [
        ("ok", "pinned"),
        ("before", "before_grant"),
        ("expired", "expired"),
        ("short", "expires_before_review"),
        ("old", "stale"),
        ("lab", "identity_mismatch"),
        ("no_version", "identity_unconfirmed"),
        ("mixed", "unknown"),
        ("superseded", "stale"),
        ("multiple", "pinned"),
        ("version", "identity_mismatch"),
        ("note", "insufficient_evidence"),
        ("invalid", "unknown"),
        ("empty", None),
    ],
)
def test_snapshot_classifies_once_per_group(isolated, monkeypatch, case, expected):
    from datetime import date
    from types import SimpleNamespace

    from pjt03.common.clock import millis
    from pjt03.daily.desk import minute
    from pjt03.discovery.board import token
    from pjt03.discovery.parsers import durability
    from pjt03.discovery.pipeline import reference
    from pjt03.operations.record_updates import snapshot

    store, clock = isolated
    _, get = arrange(isolated, monkeypatch)
    setup = store.get("SETUP", "READY")
    data = json.loads(get(CURVE))
    row = data["releases"][0]
    day = date.fromisoformat(DAY)
    seen = millis(clock.now())
    rule = next(iter(setup["record_grants"].values()))
    if case == "before":
        rule["issued_at"] = seen + 1
    elif case in {"expired", "short"}:
        rule["until"] = millis(minute(day, 7, 15 if case == "short" else 0))
    elif case in {"old", "superseded"}:
        row["day"] = "2026-12-10"
    elif case == "lab":
        row["lab"] = "Meta"
    elif case == "no_version":
        row["model"] = "Orchid"
    elif case == "version":
        data["releases"].append(dict(row, id="fixture-second", model="Orchid 2.2"))
    elif case == "note":
        row["note"] = "Unverified change"
    setup["record_grants"] = {grant_id(setup, rule): None if case == "invalid" else rule}
    if case == "mixed":
        future = dict(rule, issued_at=seen + 1)
        expired = dict(rule, until=seen)
        setup["record_grants"] = {grant_id(setup, g): g for g in (future, expired)}
    if case in {"superseded", "multiple"}:
        old = dict(rule, until=seen)
        setup["record_grants"] = {grant_id(setup, old): old, **setup["record_grants"]}
    hits = () if case == "empty" else durability(data)[1]
    run = SimpleNamespace(
        route="durability", status="DONE" if hits else "EMPTY", observed_at=seen, items=hits
    )
    desk = SimpleNamespace(now=clock.now, permit=SimpleNamespace(excluded=set()))
    items = [dict(id=token(reference(h)), reason="EVIDENCE_REQUIRED", verified=False) for h in hits]
    board = dict(view=dict(items=items))
    cached = snapshot(desk, day, setup, board, SimpleNamespace(results=[run]), data)
    assert bool(cached) == (expected == "pinned")
    assert board["record_counts"] == ({expected: 1} if expected else {})
    assert run.observed_at == seen


def test_board_retry_keeps_denial_without_copying_evidence(isolated, monkeypatch):
    from pjt03.operations.discovery import BOARD

    store, clock = isolated
    calls, _ = arrange(isolated, monkeypatch, note="No specific update")
    assert wake(isolated) == "WAITING"
    counts = {"insufficient_evidence": 1}
    assert store.get(BOARD, DAY)["record_counts"] == counts
    clock.advance(900)
    wake(isolated)
    clock.at = early.START.replace(hour=18, minute=3)
    wake(isolated)
    assert store.get(BOARD, DAY)["record_counts"] == counts
    assert store.get("NIGHT", DAY)["record_counts"] == counts
    assert not store.get("CACHE", "BRIEFS#" + DAY)
    assert not set(calls).intersection({"select", "article", "check", "question"})
