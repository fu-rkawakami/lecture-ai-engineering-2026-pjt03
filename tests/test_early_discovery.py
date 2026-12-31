"""Owner-only four-route selection. Fixtures never call a provider or public feed."""

import json
from datetime import timedelta
from unittest.mock import Mock

import pytest
from test_discovery_pipeline import CURVE, DATA, FEED, HUB, MODELS, URL, reply
from test_early_harvest import ir
from test_early_operations import isolated as isolated
from test_operations import call, mock_services, wake
from test_operations import env as env
from test_operations_discovery import proposal

from pjt03.adapters import models
from pjt03.common.clock import millis
from pjt03.common.config import Hold, encoded
from pjt03.daily import early
from pjt03.daily.harvest import HarvestError
from pjt03.editorial.selection import ROOT
from pjt03.operations import discovery
from pjt03.reader.contract import ApiError


def services(env, monkeypatch, *, empty=False, legacy=True):
    store, _ = env
    setup = store.get("SETUP", "READY")
    discovery.configure(
        setup,
        dict(
            routes=["durability", "hf_hub", "web_search"],
            metadata=True,
            search_bounds_verified=True,
            policy_id="early-example",
            min_interval_s=300,
            until=millis(early.STOP),
        ),
    )
    store.commit(setup)
    decode_search = models.decode_reply
    calls = mock_services(
        env, monkeypatch, lambda at, **kw: "" if empty else ir(at=at, **kw), legacy=legacy
    )
    decode_article = models.decode_reply
    monkeypatch.setattr(
        models,
        "decode_reply",
        lambda route, res: (decode_search if "output" in res.body else decode_article)(route, res),
    )
    sample = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_text())[0]
    page = (
        '<article><h1>Rain 1.0</h1><time datetime="2026-12-16T05:00:00Z"></time>'
        + "".join(f"<p>{line}</p>" for line in sample["facts"])
        + "</article>"
    ).encode()
    curve = encoded(DATA).replace(b"2027-02-07", b"2026-12-16").replace(b"Feb 2027", b"Dec 2026")
    hub = encoded(MODELS).replace(b"2027-02-06", b"2026-12-15")
    paragraphs = "".join(f"<p>{line}</p>" for line in sample["facts"])
    feed = (
        f'<rss version="2.0"><channel><item><title>Rain 1.0</title><link>{URL}</link>'
        "<pubDate>Wed, 16 Dec 2026 05:00:00 GMT</pubDate>"
        f"<description><![CDATA[{paragraphs}]]></description></item></channel></rss>"
    ).encode()
    replies = {
        URL: page,
        FEED: feed,
        CURVE: curve,
        HUB.format("createdAt"): hub,
        HUB.format("trendingScore"): hub,
    }
    get = Mock(side_effect=lambda url, allowed, **kw: replies[url])
    search = Mock(return_value=models.WireReply(200, reply()))
    monkeypatch.setattr(discovery, "safe_get", get)
    monkeypatch.setattr(discovery, "send_search", search)
    return calls, get, search


def request_draft(env, view, *, feed=""):
    data = dict(
        proposal(view),
        date="2026-12-16",
        feed=feed,
        draft=True,
        draft_basis="https://lab.example.org/terms",
    )
    assert len(data["ids"]) == 2
    call(env, "admin/discovery/primary", data)


@pytest.mark.parametrize("feed", ["", FEED], ids=["page", "formatted-rss"])
def test_early_four_routes_wait_for_owner_then_rank_and_publish(isolated, monkeypatch, feed):
    store, clock = isolated
    calls, get, search = services(isolated, monkeypatch)
    assert wake(isolated) == "WAITING"
    assert calls == ["rss"] and get.call_count == 3 and search.call_count == 2
    with pytest.raises(ApiError):
        call(isolated, "admin/discovery", user="reader")
    view = call(isolated, "admin/discovery")
    assert view["can_register"] and view["can_draft"]
    assert view["draft_until"] == "2026-12-16T18:00:00+09:00"
    assert [r["status"] for r in view["routes"]] == ["DONE"] * 4
    request_draft(isolated, view, feed=feed)
    clock.advance(900)
    assert wake(isolated) == "WAITING"
    assert get.call_count == 3 and calls == ["rss"]
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    assert search.call_count == 2 and get.call_count == 4 and get.call_args.args[0] == (feed or URL)
    assert calls[:3] == ["rss", "select", "select"]
    assert calls.count("article") == 2
    after = call(isolated, "admin/discovery")
    assert not after["can_draft"]
    product = next(i for i in after["items"] if i["url"] == URL)
    assert product["reason"] == "DRAFT_REVIEW" and product["verified"]
    desk = call(isolated, "admin/desk")
    drafts = desk["articles"]
    assert len(drafts) == 2
    outcomes = {r["source_id"]: r for r in desk["insights"]["days"][-1]["source_outcomes"]}
    paper, release = sorted(drafts, key=lambda d: d["id"] == product["id"])
    assert paper["discovery_source_ids"] == ["arxiv"]
    assert release["discovery_source_ids"] == ["durability", "web_search.en", "web_search.ja"]
    for draft in drafts:
        assert draft["evidence_sources"] == [
            dict(
                display_name=draft["source"],
                url=draft["url"],
                fact_indices=list(range(len(draft["facts"]))),
            )
        ]
        for source in draft["discovery_source_ids"]:
            assert outcomes[source]["reached"] == 1
    assert outcomes["hf_hub"]["reached"] == 0
    assert not call(isolated, "v1/news")["items"]
    for draft in drafts:
        call(
            isolated,
            "admin/decision",
            dict(
                id=draft["id"],
                version=draft["version"],
                action="approve_both",
                confirmed=True,
                confirmed_article_format="legacy",
                reason="照合済み",
            ),
        )
    clock.at = early.START.replace(day=17, hour=7)
    assert wake(isolated) == "PUBLISHED"
    with pytest.raises(ApiError):
        call(isolated, "v1/news", user="reader")
    listing = call(isolated, "v1/news")["items"]
    assert len(listing) == 2
    assert sum(item["news_kind"] == "product" for item in listing) == 1
    assert store.get("NEWS", product["id"])["release"]["rights"]["routes"] == [
        "durability",
        "web_search",
    ]
    clock.advance(900)
    assert wake(isolated) == "OK"
    assert not store.get("NEWS", product["id"])["evidence"]["facts"]
    expired = call(isolated, "admin/desk")
    assert all(d["evidence_sources"] is None for d in expired["articles"])
    day = next(d for d in expired["insights"]["days"] if d["day"] == "2026-12-17")
    assert day["source_outcomes"] == list(outcomes.values())
    assert get.call_count == 4 and search.call_count == 2


def test_early_empty_paper_retry_preserves_products_without_repeat_search(isolated, monkeypatch):
    _, clock = isolated
    calls, get, search = services(isolated, monkeypatch, empty=True)
    assert wake(isolated) == "WAITING"
    assert call(isolated, "admin/discovery")["can_register"]
    clock.advance(3600)
    assert wake(isolated) == "WAITING"
    assert calls == ["rss", "rss"]
    view = call(isolated, "admin/discovery")
    assert view["can_register"] and view["can_draft"]
    request_draft(isolated, view)
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    assert calls == ["rss", "rss", "rss", "select", "article", "check", "question"]
    assert get.call_count == 4 and search.call_count == 2
    (draft,) = call(isolated, "admin/desk")["articles"]
    assert draft["release_granted"]
    assert not call(isolated, "v1/news")["items"]


def test_interrupted_primary_is_not_reissued_or_hidden(isolated, monkeypatch):
    store, clock = isolated
    calls, get, search = services(isolated, monkeypatch)
    assert wake(isolated) == "WAITING"
    view = call(isolated, "admin/discovery")
    request_draft(isolated, view)
    row = store.get(discovery.BOARD, view["day"])
    row["requests"][0]["status"] = "STARTED"
    store.commit(row)
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "PARTIAL"
    assert calls.count("article") == 1 and get.call_count == 3 and search.call_count == 2
    assert store.get("NIGHT", view["day"])["technical"] == 1
    assert not call(isolated, "admin/discovery")["can_draft"]
    clock.advance(900)
    assert wake(isolated) == "PARTIAL"
    assert get.call_count == 3 and search.call_count == 2


def test_detailed_product_reaches_owner_only_after_full_check(isolated, monkeypatch):
    from test_editorial import unanimous

    store, clock = isolated
    calls, _, search = services(isolated, monkeypatch, empty=True)
    assert wake(isolated) == "WAITING"
    clock.advance(900)
    assert wake(isolated) == "WAITING"
    request_draft(isolated, call(isolated, "admin/discovery"))
    clock.at = early.START.replace(hour=18, minute=3)
    draft = dict(
        json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_text())[0]["responses"][
            "article"
        ],
        detail="新しい検索手順は同じ質問を使って調べました。",
        significance="検索方法の採用を判断するには比較条件を確認しましょう。",
        example="例えば案内所を想定し、問い合わせを同じ順で試します。",
    )
    send = models.send_once
    outputs = []

    def detailed(route, instruction, data, max_outputs, *, api_key, legacy_selection=False):
        reply = send(
            route,
            instruction,
            data,
            max_outputs,
            api_key=api_key,
            legacy_selection=legacy_selection,
        )
        stage = calls[-1]
        if stage == "article":
            outputs.append(max_outputs)
            assert instruction.startswith((ROOT / "prompts/release-article.txt").read_text())
            reply.body["text"] = json.dumps(draft)
        elif stage == "check":
            check = unanimous(draft, [0, 1])
            check["reference"] = json.loads(data)["reference"]
            reply.body["text"] = json.dumps(check)
        return reply

    monkeypatch.setattr(models, "send_once", detailed)
    assert wake(isolated) == "DONE"
    assert outputs == [8192]
    assert search.call_count == 2 and calls == [
        "rss",
        "rss",
        "select",
        "article",
        "check",
        "question",
    ]
    (news,) = store.query("NEWS", "")
    assert news["state"] == "READY" and news["release"]
    assert {"detail", "significance", "example"} <= {c["field"] for c in news["evidence"]["claims"]}
    assert not call(isolated, "v1/news")["items"]


@pytest.mark.parametrize(
    ("verdict", "origin"),
    [("不足", "judge"), ("一致", "validation"), ("前提不足", "judge"), ("妥当", "validation")],
)
def test_product_check_origin_without_approval(isolated, monkeypatch, verdict, origin):
    store, clock = isolated
    calls, _, search = services(isolated, monkeypatch, empty=True)
    assert wake(isolated) == "WAITING"
    clock.advance(900)
    assert wake(isolated) == "WAITING"
    request_draft(isolated, call(isolated, "admin/discovery"))
    clock.at = early.START.replace(hour=18, minute=3)
    send = models.send_once

    premise = verdict in ("前提不足", "妥当")

    def missing_evidence(*args, **kwargs):
        reply = send(*args, **kwargs)
        if calls[-1] == "check":
            body = json.loads(reply.body["text"])
            if premise:
                claim = next(c for c in body["claims"] if c["verdicts"][0]["kind"] == "inference")
                claim["verdicts"][0].update(verdict=verdict, evidence=[])
            else:
                body["claims"][0]["verdicts"][0].update(verdict=verdict, evidence=[])
            reply.body["text"] = json.dumps(body)
        return reply

    monkeypatch.setattr(models, "send_once", missing_evidence)
    assert wake(isolated) == "DONE"
    desk = call(isolated, "admin/desk")
    assert not desk["reviews"] and desk["review_count"] == 0
    (review,) = desk["product_holds"]
    if premise:
        assert review["reason"] == "PREMISE_REQUIRED"
        text = "考察を裏付ける事実が不足" if origin == "judge" else "根拠とする事実の指定なし"
        assert text in review["premise_summary"]
    else:
        assert review["reason"] == "EVIDENCE_REQUIRED" and "premise_summary" not in review
    assert review["check_origin"] == origin
    assert not list(store.query("REVIEW", ""))
    assert search.call_count == 2 and calls.count("check") == 1
    assert not list(store.query("NEWS", ""))
    assert not call(isolated, "v1/news")["items"]
    if origin == "judge":
        setup = store.get("SETUP", "READY")
        setup["revoked"] = millis(clock.now())
        store.commit(setup)
        assert not call(isolated, "admin/desk").get("product_holds")
    else:
        clock.at = early.START.replace(hour=6, minute=45) + timedelta(days=1)
        assert not call(isolated, "admin/desk")["product_holds"]


def test_no_product_material_or_model_call_without_consent(isolated, monkeypatch):
    store, clock = isolated
    calls, get, search = services(isolated, monkeypatch, empty=True)
    assert wake(isolated) == "WAITING"
    clock.advance(3600)
    assert wake(isolated) == "WAITING"
    view = call(isolated, "admin/discovery")
    assert view["can_draft"] and any(item["reviewable"] for item in view["items"])
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    assert not call(isolated, "admin/discovery")["can_draft"]
    assert search.call_count == 2 and calls == ["rss", "rss", "rss"]
    assert all(req.args[0] != URL for req in get.call_args_list)
    assert not list(store.query("NEWS", ""))


@pytest.mark.parametrize("offset", [timedelta(0), timedelta(milliseconds=1)])
def test_owner_approval_cutoff_without_comment(isolated, monkeypatch, offset):
    store, clock = isolated
    services(isolated, monkeypatch)
    assert wake(isolated) == "WAITING"
    request_draft(isolated, call(isolated, "admin/discovery"))
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    drafts = call(isolated, "admin/desk")["articles"]
    assert {bool(item.get("release_granted")) for item in drafts} == {True, False}
    clock.at = early.START.replace(day=17, hour=6, minute=45) + offset
    for item in drafts:
        data = dict(
            id=item["id"],
            version=item["version"],
            action="approve",
            confirmed=True,
            confirmed_article_format="legacy",
            reason="  " if item.get("release_granted") else "",
        )
        with pytest.raises(Hold, match="INVALID_OUTPUT"):
            call(
                isolated,
                "admin/decision",
                dict(
                    {k: v for k, v in data.items() if k != "confirmed_article_format"},
                    action="reject",
                ),
            )
        if offset:
            with pytest.raises(Hold, match="WINDOW_CLOSED"):
                call(isolated, "admin/decision", data)
        else:
            call(isolated, "admin/decision", data)
            assert (
                store.get("DECISION#" + item["id"], f"V#{item['version']}")["reason"]
                == "承認（コメントなし）"
            )
    clock.at = early.START.replace(day=17, hour=7)
    wake(isolated)
    assert len(call(isolated, "v1/news")["items"]) == (0 if offset else 2)


def test_terminal_rss_error_keeps_product_review_and_reports_partial(isolated, monkeypatch):
    store, clock = isolated
    calls, get, search = services(isolated, monkeypatch)
    rss = Mock(side_effect=HarvestError("INVALID_FEED"))
    monkeypatch.setattr("pjt03.daily.jobs.collect", rss)
    assert wake(isolated) == "WAITING"
    view = call(isolated, "admin/discovery")
    assert view["routes"][0]["status"] == "HELD"
    request_draft(isolated, view)
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "PARTIAL"
    run = store.get("NIGHT", view["day"])
    assert run["reason"] == "INVALID_FEED" and run["technical"] == 1
    assert calls == ["select", "article", "check", "question"]
    assert rss.call_count == 1 and get.call_count == 4 and search.call_count == 2
    (draft,) = call(isolated, "admin/desk")["articles"]
    assert draft["release_granted"] and not call(isolated, "v1/news")["items"]


@pytest.mark.parametrize("reason", ["PURPOSE_DENIED", "OUTCOME_UNKNOWN", "STORE_UNAVAILABLE"])
def test_global_failures_do_not_open_other_routes(isolated, monkeypatch, reason):
    calls, get, search = services(isolated, monkeypatch)
    monkeypatch.setattr("pjt03.daily.jobs.collect", Mock(side_effect=HarvestError(reason)))
    assert wake(isolated) == "FAILED"
    assert not calls and not get.called and not search.called


def test_waiting_rss_keeps_its_retry_and_board(isolated, monkeypatch):
    from pjt03.daily import jobs

    _, clock = isolated
    calls, get, search = services(isolated, monkeypatch)
    collect = jobs.collect
    attempts = []

    def attempt(*args, **kwargs):
        attempts.append(clock.now())
        if len(attempts) == 1:
            raise HarvestError("TEMPORARY_FAILURE", retry_at=millis(clock.now()) + 900_000)
        return collect(*args, **kwargs)

    monkeypatch.setattr(jobs, "collect", attempt)
    assert wake(isolated) == "WAITING"
    assert not call(isolated, "admin/discovery")["can_register"]
    clock.advance(900)
    assert wake(isolated) == "WAITING"
    view = call(isolated, "admin/discovery")
    assert view["can_register"] and view["routes"][0]["status"] == "DONE"
    assert len(attempts) == 2 and calls == ["rss"]
    assert get.call_count == 3 and search.call_count == 2


def fail_first_board_write(store, monkeypatch):
    commit = store.commit
    conflicts = []

    def race(*rows, **kwargs):
        if not conflicts and any(r["pk"] == discovery.BOARD for r in rows):
            conflicts.append(True)
            raise discovery.Conflict()
        return commit(*rows, **kwargs)

    monkeypatch.setattr(store, "commit", race)
    return conflicts


def test_conflict_when_saving_candidates_resumes_from_cached_routes(isolated, monkeypatch):
    store, clock = isolated
    calls, get, search = services(isolated, monkeypatch)
    conflicts = fail_first_board_write(store, monkeypatch)
    assert wake(isolated) == "WAITING"
    assert conflicts and not call(isolated, "admin/discovery")["can_register"]
    clock.advance(900)
    assert wake(isolated) == "WAITING"
    assert call(isolated, "admin/discovery")["can_register"]
    assert calls == ["rss"] and get.call_count == 3 and search.call_count == 2


def test_feed_refusal_survives_board_race_without_product_grant(isolated, monkeypatch):
    from pjt03.adapters.feed_http import HttpsFeed, Reply

    store, clock = isolated
    calls, get, search = services(isolated, monkeypatch)
    rss = Mock(return_value=Reply(403))
    monkeypatch.setattr(HttpsFeed, "get", rss)
    conflicts = fail_first_board_write(store, monkeypatch)
    assert wake(isolated) == "WAITING" and conflicts
    clock.advance(900)
    assert wake(isolated) == "WAITING"
    view = call(isolated, "admin/discovery")
    assert view["can_register"]
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "PARTIAL"
    run = store.get("NIGHT", view["day"])
    assert run["reason"] == "FETCH_REFUSED" and run["technical"] == 1
    assert not calls and rss.call_count == 1 and search.call_count == 2 and get.call_count == 3
    assert not call(isolated, "admin/desk")["articles"]


def test_product_premise_summary_and_replacement(monkeypatch):
    from pjt03.operations import discovery

    item = dict(id="example", title="架空の製品")
    board = dict(day="2026-12-23", items=[item])
    monkeypatch.setattr(discovery, "dashboard", lambda store, clock: board)
    req = dict(rights=dict(event=item["id"]))

    def update(status, diagnostic):
        discovery._outcome(
            dict(view=board),
            req,
            status,
            dict(reason="PREMISE_REQUIRED", check_origin="validation", premise_check=diagnostic),
        )
        return discovery.held_reviews(None, None)

    diag = dict(field="related_note", category="NOTE_AS_FACT")
    (review,) = update("DRAFT_HELD", diag)
    assert review["premise_summary"] == "関連講義の視点（考察を事実として分類）"
    (review,) = update("DRAFT_HELD", dict(diag, text="secret"))
    assert "premise_summary" not in review and "premise_check" not in item
    assert update("DRAFT_REVIEW", diag) == []
    assert "check_origin" not in item


@pytest.mark.parametrize("legacy", [False, True])
def test_initial_reached_survives_interrupted_enqueue(isolated, monkeypatch, legacy):
    from pjt03.daily.calls import Pause
    from pjt03.daily.desk import Desk

    store, clock = isolated
    _, _, search = services(isolated, monkeypatch)
    assert wake(isolated) == "WAITING"
    request_draft(isolated, call(isolated, "admin/discovery"))
    clock.at = early.START.replace(hour=18, minute=3)
    enqueue = Desk.enqueue

    def interrupt(self, *args, **kwargs):
        if legacy:
            kwargs.pop("source_ids", None)
        assert enqueue(self, *args, **kwargs)
        raise Pause("TIME_SLICE")

    with monkeypatch.context() as patch:
        patch.setattr(Desk, "enqueue", interrupt)
        assert wake(isolated) == "WAITING"
    assert len(call(isolated, "admin/desk")["articles"]) == 1
    clock.advance(900)
    assert wake(isolated) == "DONE"
    assert search.call_count == 2
    night = store.get("NIGHT", "2026-12-17")
    if legacy:
        dashboard = call(isolated, "admin/desk")
        outcomes = dashboard["insights"]["days"][-1]["source_outcomes"]
        assert all(row["reached"] is None for row in outcomes)
    assert night.get("source_reached") == (
        None
        if legacy
        else {
            "arxiv": 1,
            "durability": 1,
            "web_search.ja": 1,
            "web_search.en": 1,
        }
    )
