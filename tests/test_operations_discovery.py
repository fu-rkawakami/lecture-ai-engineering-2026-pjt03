"""Offline operator to night-job contracts. No secrets or network."""

from datetime import date, timedelta
from unittest.mock import Mock

import pytest
from test_discovery_pipeline import CURVE, DATA, FEED, MODELS, UNTIL, URL, XML, reply
from test_early_operations import isolated as isolated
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
    search_hit = next(i for i in view["items"] if i["routes"] == ["web_search"])
    assert search_hit["cited"] and search_hit["priority"] in range(1, 4)
    assert not search_hit["verified"] and "first_seen" not in search_hit
    assert call(env, "admin/discovery") == view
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

    def spy_send(route, instruction, data, max_outputs, *, api_key, legacy_selection=False):
        sent.append(data)
        return orig_send(
            route,
            instruction,
            data,
            max_outputs,
            api_key=api_key,
            legacy_selection=legacy_selection,
        )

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

    def spy_send(route, instruction, data, max_outputs, *, api_key, legacy_selection=False):
        sent.append(data)
        return orig_send(
            route,
            instruction,
            data,
            max_outputs,
            api_key=api_key,
            legacy_selection=legacy_selection,
        )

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
        confirmed_article_format="legacy",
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
    progress = call(env, "admin/discovery")["progress"]
    reached = {r["sk"] for r in store.query("NEWS", "") if r["due"] == progress["day"]}
    assert decision["id"] in reached
    board = store.get(discovery.BOARD, progress["day"])
    items = board["view"]["items"]
    verified = {item["id"] for item in items if item["verified"]}
    # Two discovery hits now refer to one age-checked event, not two candidate tokens.
    release = next(item for item in items if item["id"] == decision["id"])
    assert release["verified"] and release["routes"] == ["durability", "web_search"]
    assert not verified.intersection(board["refs"])
    assert reached <= verified
    assert progress["merged"] == len(items)
    assert progress["fresh"] == len(verified)
    assert (
        0
        < len(reached)
        == progress["drafted"]
        <= progress["evidence"]
        <= progress["fresh"]
        <= progress["merged"]
    )
    clock.at = MORNING - timedelta(minutes=15)
    call(env, "admin/decision", decision)
    closed = call(env, "admin/discovery")
    assert not closed["items"] and closed["progress"] == progress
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


@pytest.mark.parametrize("boundary", ["grant", "route_plan", None])
def test_recent_outcomes_across_pages(env, monkeypatch, boundary):
    from pjt03.common.config import digest

    store, _ = env
    plan = dict(routes=["durability"])
    binding = dict(grant="g", route_plan=digest(encoded(plan)))
    latest = EVENING.date()
    days = [(latest - timedelta(days=i)).isoformat() for i in range(8)]
    for i in (1, 3, 6, 7):
        row = dict(pk="NIGHT", sk=days[i], **binding)
        row["route_outcomes"] = dict(durability=dict(status="DONE", count=i))
        if boundary and i == 3:
            row[boundary] = "changed"
        if i >= 6:
            row["discovery_progress"] = dict(day=days[i])
        store.commit(row)
    store.commit(dict(pk="NIGHT", sk=days[2] + "#other"))
    query = store.client.query
    pages = []

    def split(**kw):
        assert kw["ConsistentRead"] is True
        pages.append(kw.get("ExclusiveStartKey"))
        response = query(**kw, Limit=3)
        response["Items"].reverse()
        return response

    monkeypatch.setattr(store.client, "query", split)
    last, snapshot = discovery._last_outcomes(store, binding, plan, latest)
    assert len(pages) == 2 and pages[0] is None and pages[1]
    assert last["durability"] == dict(day=days[1], status="DONE", count=1)
    assert snapshot.get("sk") == (None if boundary else days[6])


@pytest.mark.parametrize("fault", ["duplicate", "wrong_partition", "timeout"])
def test_incomplete_history_is_not_a_result(env, monkeypatch, fault):
    from pjt03.adapters.dynamo import Conflict, pack

    store, _ = env
    day = EVENING.date()
    key = pack(dict(pk=store.partition("NIGHT"), sk=day.isoformat()))
    other = pack(dict(pk="other", sk=day.isoformat()))
    end = {
        "duplicate": dict(Items=[key]),
        "wrong_partition": dict(Items=[other]),
        "timeout": TimeoutError(),
    }
    query = Mock(side_effect=[dict(Items=[key], LastEvaluatedKey=key), end[fault]])
    monkeypatch.setattr(store.client, "query", query)
    with pytest.raises(TimeoutError if fault == "timeout" else Conflict):
        next(store.recent_days("NIGHT", day, 6))


def test_closed_window_retains_last_outcome(env, monkeypatch):
    from datetime import date, datetime

    store, clock = env
    get, search = setup(env, monkeypatch)
    assert run(env) == "WAITING"
    opened = call(env, "admin/discovery")
    expected = [
        dict(day=opened["day"], count=r["count"], status=r["status"]) for r in opened["routes"]
    ]
    assert len(expected) == 4
    assert get.call_count == 3 and search.call_count == 2

    for moment in (MORNING - timedelta(minutes=15), EVENING + timedelta(days=1, minutes=-15)):
        clock.at = moment
        closed = call(env, "admin/discovery")
        assert closed["enabled"] is True
        assert closed["window_open"] is False
        assert closed["can_register"] is False
        assert not closed["items"]
        assert isinstance(closed["next_at"], str)
        assert datetime.fromisoformat(closed["next_at"]) == EVENING + timedelta(days=1)
        assert len(closed["routes"]) == len(expected)
        for route, prior in zip(closed["routes"], expected, strict=True):
            assert route["status"] != "DISABLED", closed["routes"]
            if route["id"] == "arxiv":
                continue
            outcome = route["last_outcome"]
            assert date.fromisoformat(outcome["day"]).isoformat() == outcome["day"]
            assert outcome["day"] == prior["day"]
            assert outcome["count"] == prior["count"]
            assert outcome["status"] == prior["status"]
            if route["id"] == "durability":
                assert outcome["dated_count"] == opened["routes"][1]["dated_count"]
        assert get.call_count == 3 and search.call_count == 2

    clock.at = EVENING + timedelta(days=1)
    pending = call(env, "admin/discovery")
    assert pending["window_open"] and not pending["items"]
    assert pending["routes"][1]["last_outcome"]["day"] == opened["day"]
    assert all(r["status"] == "PENDING" for r in pending["routes"])
    clock.at += timedelta(days=1)
    after_gap = call(env, "admin/discovery")
    assert after_gap["routes"][1]["last_outcome"]["day"] == opened["day"]
    row = store.get("NIGHT", opened["day"])
    for key in ("grant", "route_plan"):
        original = row[key]
        row[key] = "other"
        store.commit(row)
        assert all("last_outcome" not in r for r in call(env, "admin/discovery")["routes"])
        row[key] = original
    assert get.call_count == 3 and search.call_count == 2


def test_owner_next_start_respects_final_day_and_policy():
    from pjt03.common.clock import millis
    from pjt03.daily import early

    day = early.LAST.date() - timedelta(days=1)
    slot = early.LAST.replace(day=26, hour=16)
    assert discovery._next_start(day, "early", millis(early.STOP)) == slot.isoformat()
    assert discovery._next_start(day, "early", millis(slot)) is None
    assert discovery._next_start(date(2027, 3, 1), "early", None) == "2027-03-01T16:00:00+09:00"


def test_final_owner_afternoon_keeps_closed_issue_aggregates(isolated):
    from pjt03.common.clock import millis
    from pjt03.common.config import digest
    from pjt03.daily import early

    store, clock = isolated
    binding = store.get("SETUP", "READY")
    plan = dict(
        routes=["durability", "hf_hub"],
        policy_id="fixture",
        until=millis(early.STOP),
        min_interval_s=300,
        metadata=True,
        search_bounds_verified=False,
    )
    discovery.configure(binding, plan)
    final = early.LAST.date().isoformat()
    store.commit(
        binding,
        dict(
            pk="NIGHT",
            sk=final,
            grant=binding["grant"],
            route_plan=digest(encoded(plan)),
            route_outcomes=dict(
                durability=dict(status="EMPTY", count=0, other="private"),
                hf_hub=dict(status="HELD", count=0),
            ),
        ),
    )
    clock.at = early.LAST.replace(hour=12)
    report = call(isolated, "admin/discovery")
    assert (
        report["day"] == final
        and not report["window_open"]
        and report["next_at"] == "2026-12-27T16:00:00+09:00"
    )
    assert not report["can_register"] and not report["items"]
    routes = {r["id"]: r for r in report["routes"]}
    assert routes["durability"]["last_outcome"] == dict(day=final, status="EMPTY", count=0)
    assert routes["hf_hub"]["last_outcome"]["count"] is None
    assert routes["web_search"]["status"] == "DISABLED"


def test_progress_separates_age_rights_and_draft_without_double_count():
    from pjt03.operations.candidate_view import progress

    items = [dict(id=k, verified=True) for k in ("verification_only", "accepted", "held")]
    active = dict(view=dict(day="2027-02-08", total=len(items), items=items))
    rows = [dict(event_id="held", check_origin="judge"), dict(event_id="accepted", status="DRAFT")]
    received = {"stale", "accepted", "held"}
    fresh = received - {"stale"}
    counts = progress(active, rows, {"accepted"}, received, fresh)
    assert [counts[k] for k in ("merged", "fresh", "evidence", "drafted")] == [4, 3, 2, 1]
    assert counts["reasons"] == {"鮮度切れ": 1, "原稿作成の許可・対象外": 1, "照合不通過": 1}
    assert counts == progress(active, rows + rows, {"accepted"}, received, fresh)
    active["view"]["total"] += 1
    incomplete = progress(active, rows, {"accepted"}, received, fresh)
    assert incomplete["merged"] is None and incomplete["fresh"] is None


def test_missing_citation_never_exposes_metadata_or_reissues_search(env, monkeypatch):
    store, _ = env
    get, search = setup(env, monkeypatch)
    run(env)
    report = call(env, "admin/discovery")
    board = store.get(discovery.BOARD, report["day"])
    item = next(i for i in board["view"]["items"] if i["routes"] == ["web_search"])
    item.pop("cited")
    item.update(title="private-citation-title", url="https://missing.example.test/")
    store.commit(board)
    exposed = call(env, "admin/discovery")
    assert exposed["hidden_search"] == 1
    assert b"private-citation-title" not in encoded(exposed)
    assert b"missing.example.test" not in encoded(exposed)
    assert get.call_count == 3 and search.call_count == 2


def test_selection_limits_are_not_generation_failures():
    from pjt03.operations.candidate_view import progress

    active = dict(view=dict(day="2026-12-23", total=0, items=[]))
    rows = [
        dict(event_id="a", reason="SELECT_OUTPUT_LIMIT"),
        dict(event_id="b", reason="INPUT_TOO_LARGE"),
        dict(event_id="c", reason="INPUT_TOO_LARGE", selection={"primary": 3}),
        dict(event_id="d", reason="ARTICLE_OUTPUT_LIMIT"),
        dict(event_id="e", reason="CHECK_OUTPUT_LIMIT"),
    ]
    result = progress(active, rows, set(), set(), set())
    assert result["reasons"] == {
        "選定の出力上限": 1,
        "選定の入力上限": 1,
        "原稿作成保留": 1,
        "原稿生成の出力上限": 1,
        "照合の出力上限": 1,
    }
    assert result["drafted"] == 0


def test_search_snapshot_overlap():
    from types import SimpleNamespace

    from pjt03.discovery.board import token
    from pjt03.discovery.pipeline import Batch, reference
    from pjt03.discovery.runs import Result
    from pjt03.discovery.types import Hit

    shared_ja = Hit("web_search", "https://example.org/r1", "発表1", "https://example.org/r1")
    shared_en = Hit("web_search", "https://example.org/r1", "Rel 1", "https://example.org/r1")
    paper_hit = Hit(
        "web_search",
        "https://arxiv.org/abs/2702.00001",
        "Paper",
        "https://arxiv.org/abs/2702.00001",
    )
    en_only = Hit("web_search", "https://example.org/r2", "Rel 2", "https://example.org/r2")
    durability_hit = Hit("durability", "d1", "Other", "https://example.org/d1")
    assert reference(shared_ja) == reference(shared_en)

    paper_ref = reference(paper_hit)
    shared_ref = reference(shared_ja)
    en_only_ref = reference(en_only)
    batch = Batch(
        results=(
            Result("durability", "releases", "DONE", 1, items=(durability_hit,)),
            Result("web_search", "ja", "DONE", 1, items=(shared_ja, shared_ja, paper_hit)),
            Result("web_search", "en", "DONE", 2, items=(shared_en, en_only)),
        ),
        events=(
            SimpleNamespace(event_id="paper-matched", routes=("arxiv", "web_search")),
            SimpleNamespace(event_id="paper-only", routes=("arxiv",)),
            SimpleNamespace(event_id="product-1", routes=("durability", "web_search")),
        ),
        held={},
        references={
            "paper-matched": (("arxiv", "HIT#a#1"), paper_ref),
            "paper-only": (("arxiv", "HIT#b#1"),),
            "product-1": (reference(durability_hit), en_only_ref),
        },
        paper_holds=0,
    )
    snap = discovery._search_snapshot(batch, dict(routes=["durability", "web_search"]))
    assert set(snap) == {"search_results", "search_refs", "paper_search"}
    assert snap["search_results"] == {
        "ja": dict(status="DONE", count=2, reason=""),
        "en": dict(status="DONE", count=2, reason=""),
    }
    assert snap["search_refs"] == {
        token(shared_ref): ["en", "ja"],
        token(paper_ref): ["ja"],
        token(en_only_ref): ["en"],
    }
    assert snap["paper_search"] == {"paper-matched": ["ja"]}


def test_search_snapshot_empty_held_and_missing():
    from pjt03.discovery.pipeline import Batch
    from pjt03.discovery.runs import Result

    batch = Batch(
        results=(
            Result("web_search", "ja", "EMPTY", 1),
            Result("web_search", "en", "HELD", 2, reason="BUDGET_BLOCKED"),
        ),
        events=(),
        held={},
        references={},
        paper_holds=0,
    )
    plan = dict(routes=["web_search"])
    assert discovery._search_snapshot(batch, plan) == dict(
        search_results={
            "ja": dict(status="EMPTY", count=0, reason=""),
            "en": dict(status="HELD", count=None, reason="BUDGET_BLOCKED"),
        },
        search_refs={},
        paper_search={},
    )
    partial = Batch(
        results=(Result("web_search", "en", "HELD", 2, reason="UNKNOWN_DETAIL"),),
        events=(),
        held={},
        references={},
        paper_holds=0,
    )
    assert discovery._search_snapshot(partial, plan)["search_results"] == {
        "ja": dict(status="UNRECORDED", count=None, reason=""),
        "en": dict(status="HELD", count=None, reason="UNCONFIRMED"),
    }


def test_search_snapshot_disabled():
    from pjt03.discovery.pipeline import Batch
    from pjt03.discovery.runs import Result
    from pjt03.discovery.types import Hit

    hit = Hit("web_search", "https://example.org/r1", "Rel 1", "https://example.org/r1")
    batch = Batch(
        results=(Result("web_search", "ja", "DONE", 1, items=(hit,)),),
        events=(),
        held={},
        references={},
        paper_holds=0,
    )
    assert discovery._search_snapshot(batch, dict(routes=["durability", "hf_hub"])) == {}


def test_operator_upgrade_preserves_approvals_and_existing_attempts(isolated, monkeypatch):
    from pjt03.common.clock import millis
    from pjt03.daily import early
    from pjt03.discovery.search import QUERIES, SearchPolicy
    from pjt03.editorial.selection import ROOT

    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    from upgrade_search import upgrade_search

    store, clock = isolated
    clock.at = early.START.replace(day=19, hour=18, minute=30)
    setup_row = store.get("SETUP", "READY")
    discovery.configure(
        setup_row,
        dict(
            routes=["web_search"],
            metadata=True,
            search_bounds_verified=True,
            policy_id="early-example",
            min_interval_s=300,
            until=millis(early.STOP),
        ),
    )
    policy = SearchPolicy(131072, setup_row["discovery_plan"]["until"], True)
    setup_row["web_search"] = policy.legacy_fingerprint
    pk = "PROBE#2026-12-19"
    total_pk = "PROBE_DAY#2026-12-19"
    store.commit(
        setup_row,
        dict(
            pk=total_pk,
            sk="TOTAL",
            providers={"openai": dict(reserved=88_264, spent=0)},
            reserved_micro_usd=88_264,
            spent_micro_usd=0,
            limit_micro_usd=4_000_000,
        ),
        *(dict(pk=pk, sk="TRY#WEB#" + lang, status="UNKNOWN") for lang in QUERIES),
    )
    original = store.get("SETUP", "READY")
    total = store.get(total_pk, "TOTAL")
    old = list(store.query(pk, "TRY#"))
    args = dict(grant=original["grant"], revision=original["revision"], evidence="a" * 64)
    for replacement, reason in [
        ({"revision": 0}, "REVISION_MISMATCH"),
        ({"evidence": ""}, "INVALID_RECEIPT"),
        ({"grant": "other"}, "PERMISSION_CHANGED"),
    ]:
        with pytest.raises(Hold, match=reason):
            upgrade_search(store, clock.now(), **(args | replacement))
        assert original == store.get("SETUP", "READY")
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        upgrade_search(store, early.STOP, **args)
    upgrade_search(store, clock.now(), **args)
    assert store.get("SETUP", "READY") == dict(
        original, revision=original["revision"] + 1, web_search=policy.fingerprint
    )
    assert list(store.query(pk, "TRY#")) == old
    assert total == store.get(total_pk, "TOTAL")
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        upgrade_search(store, clock.now(), **args)
    [audit] = store.query("RESOLUTION", "")
    assert audit["action"] == "upgrade_search" and audit["action_cap"] == 25


def _arxiv(report):
    return next(r for r in report["routes"] if r["id"] == "arxiv")


def _manual_paper_case(isolated, monkeypatch, *, with_paper=True):
    from datetime import datetime

    from manual_case import begin, current, inputs
    from test_daily_harvest import issue
    from test_early_harvest import ir

    from pjt03.common.clock import JST
    from pjt03.daily.desk import Desk, minute
    from pjt03.operations import shared_run

    isolated[1].at = datetime(2027, 1, 20, 12, tzinfo=JST)
    run = begin(isolated, monkeypatch, day=date(2027, 1, 20))
    shared_run.move(run, minute(run.day, 16))
    run = current(isolated)
    store, sim, permit = shared_run.session(run)
    due = run.day + timedelta(days=1)
    rss = issue(ir(at=sim.now()), at=sim.now()) if with_paper else issue(at=sim.now())
    batch = inputs(
        run,
        feeds={"https://rss.arxiv.org/rss/cs.IR": rss},
        send=None,
        send_until=None,
    )
    return run, store, sim, permit, due, Desk(store, sim, permit), batch


def _seed_empty_board(store, desk, due):
    from pjt03.daily.harvest import Harvest

    discovery.discover(desk, due, lambda: Harvest([], 0))
    board = store.get(discovery.BOARD, due.isoformat())
    board.update(refresh_papers=False, papers_obtained=0)
    board.pop("pending_empty", None)
    for route in board["view"]["routes"]:
        if route["id"] == "arxiv":
            route["status"] = "EMPTY"
    store.commit(board)
    return store.get(discovery.BOARD, due.isoformat())


def test_manual_uncollected_papers_stay_pending_and_recover_on_real_rss(isolated, monkeypatch):
    from pjt03.daily.harvest import Harvest
    from pjt03.daily.inbox import collect
    from pjt03.operations import shared_io

    run, store, sim, permit, due, desk, batch = _manual_paper_case(isolated, monkeypatch)
    # 1. Empty return without any INBOX run must NOT finalize as EMPTY.
    with shared_io.isolated(store, sim, batch):
        discovery.discover(desk, due, lambda: Harvest([], 0))
        board = store.get(discovery.BOARD, due.isoformat())
        assert board["refresh_papers"] is True
        assert board.get("pending_empty") is True
        assert "papers_obtained" not in board
        assert _arxiv(board["view"])["status"] == "PENDING"
        assert _arxiv(discovery.dashboard(store, sim))["status"] == "PENDING"
        assert not store.get("INBOX#cs.IR", f"RUN#{run.day}")

        # 2. Subsequent legitimate 1-paper RSS recovers board, listing and counts.
        events = discovery.discover(
            desk,
            due,
            lambda: collect(store, sim.now(), purpose="early", grant=permit.grant),
        )
        assert len(events) == 1
        assert store.get("INBOX#cs.IR", f"RUN#{run.day}")["count"] == 1
        recovered = store.get(discovery.BOARD, due.isoformat())
        assert recovered["refresh_papers"] is False
        assert recovered["papers_obtained"] == 1
        assert not recovered.get("pending_empty")
        view = discovery.dashboard(store, sim)
        assert _arxiv(view)["status"] == "DONE" and _arxiv(view)["count"] == 1
        assert view["total"] == 1
        assert len([i for i in view["items"] if "arxiv" in i["routes"]]) == 1


def test_manual_existing_inconsistent_board_shows_pending_and_recovers(isolated, monkeypatch):
    from pjt03.daily.inbox import collect
    from pjt03.operations import shared_io

    _, store, sim, permit, due, desk, batch = _manual_paper_case(isolated, monkeypatch)
    with shared_io.isolated(store, sim, batch):
        # Seed an already-inconsistent board (refresh_papers=False, EMPTY, no INBOX).
        before_rev = _seed_empty_board(store, desk, due)["revision"]
        # Read-time dashboard must display PENDING without mutating the stored row.
        assert _arxiv(discovery.dashboard(store, sim))["status"] == "PENDING"
        assert store.get(discovery.BOARD, due.isoformat())["revision"] == before_rev
        # Next real 1-paper RSS recovers the board and dashboard.
        events = discovery.discover(
            desk,
            due,
            lambda: collect(store, sim.now(), purpose="early", grant=permit.grant),
        )
        assert len(events) == 1
        view = discovery.dashboard(store, sim)
        assert _arxiv(view)["status"] == "DONE" and _arxiv(view)["count"] == 1
        assert view["total"] == 1


def test_manual_collect_after_empty_board_recovers_on_next_discover(isolated, monkeypatch):
    from pjt03.daily.inbox import collect
    from pjt03.operations import shared_io

    run, store, sim, permit, due, desk, batch = _manual_paper_case(isolated, monkeypatch)
    with shared_io.isolated(store, sim, batch):
        _seed_empty_board(store, desk, due)
        # Simulate crash after INBOX DONE (count=1) is saved, before board rebuild.
        collected = collect(store, sim.now(), purpose="early", grant=permit.grant)
        assert len(collected) == 1
        assert store.get("INBOX#cs.IR", f"RUN#{run.day}")["count"] == 1
        before_rev = store.get(discovery.BOARD, due.isoformat())["revision"]
        assert _arxiv(discovery.dashboard(store, sim))["status"] == "PENDING"
        assert store.get(discovery.BOARD, due.isoformat())["revision"] == before_rev
        # Resuming discover rebuilds the board from the saved 1-paper INBOX.
        events = discovery.discover(
            desk,
            due,
            lambda: collect(store, sim.now(), purpose="early", grant=permit.grant),
        )
        assert len(events) == 1
        view = discovery.dashboard(store, sim)
        assert _arxiv(view)["status"] == "DONE" and _arxiv(view)["count"] == 1
        assert view["total"] == 1


def test_manual_old_empty_board_waiting_or_failed_keeps_source_outcome_pending(
    isolated, monkeypatch
):
    from pjt03.daily import route_outcomes
    from pjt03.operations import shared_io

    _, store, sim, permit, due, desk, batch = _manual_paper_case(isolated, monkeypatch)
    with shared_io.isolated(store, sim, batch):
        board = _seed_empty_board(store, desk, due)
        before_rev = board["revision"]
        for state in ("WAITING", "FAILED"):
            night = dict(pk="NIGHT", sk=due.isoformat(), grant=permit.grant, state=state)
            route_outcomes.capture(store, night)
            assert night["source_outcomes"]["arxiv"]["status"] == "PENDING"
            assert night["source_outcomes"]["arxiv"]["count"] is None
        # Board remains untouched by outcome capture and dashboard.
        assert _arxiv(discovery.dashboard(store, sim))["status"] == "PENDING"
        assert store.get(discovery.BOARD, due.isoformat())["revision"] == before_rev


def test_manual_filtered_papers_and_explicit_failure_are_preserved(isolated, monkeypatch):
    from pjt03.daily.harvest import Harvest
    from pjt03.operations import shared_io

    run, store, sim, permit, due, desk, batch = _manual_paper_case(isolated, monkeypatch)
    with shared_io.isolated(store, sim, batch):
        # Case A: papers_obtained > 0 with EMPTY route (legitimately filtered).
        board = _seed_empty_board(store, desk, due)
        board["papers_obtained"] = 1
        store.commit(board)
        assert _arxiv(discovery.dashboard(store, sim))["status"] == "EMPTY"
        assert discovery.discover(desk, due, lambda: Harvest([], 0)) == []
        # Case B: explicit paper_failure.
        board = store.get(discovery.BOARD, due.isoformat())
        board.update(papers_obtained=0, paper_failure="FETCH_REFUSED")
        store.commit(board)
        assert _arxiv(discovery.dashboard(store, sim))["status"] == "EMPTY"
        res = discovery.discover(desk, due, lambda: Harvest([], 0))
        assert res.source_failure == "FETCH_REFUSED"


def test_manual_legitimate_empty_inbox_stays_empty_and_resumes(isolated, monkeypatch):
    from pjt03.daily.harvest import Harvest
    from pjt03.operations import shared_io

    run, store, sim, permit, due, desk, batch = _manual_paper_case(
        isolated, monkeypatch, with_paper=False
    )
    # Seed a completed empty INBOX run for this slot (legitimate empty).
    store.commit(
        dict(
            pk="INBOX#cs.IR",
            sk=f"RUN#{run.day}",
            day=str(run.day),
            purpose="early",
            grant=permit.grant,
            status="DONE",
            count=0,
            held=0,
        )
    )
    with shared_io.isolated(store, sim, batch):
        discovery.discover(desk, due, lambda: Harvest([], 0))
        board = store.get(discovery.BOARD, due.isoformat())
        assert board["refresh_papers"] is False
        assert board["papers_obtained"] == 0
        assert not board.get("pending_empty")
        assert _arxiv(discovery.dashboard(store, sim))["status"] == "EMPTY"
        # Resume path returns papers() directly without rewriting the board.
        rev = board["revision"]
        resumed = discovery.discover(desk, due, lambda: Harvest([], 0))
        assert resumed == []
        assert store.get(discovery.BOARD, due.isoformat())["revision"] == rev


def test_non_manual_empty_harvest_keeps_existing_behavior(env, monkeypatch):
    from pjt03.daily.desk import Desk
    from pjt03.daily.harvest import Harvest
    from pjt03.operations import runtime

    setup(env, monkeypatch)
    store, clock = env
    permit = runtime.active(store, clock.now())
    due = clock.now().date() + timedelta(days=1)
    desk = Desk(store, clock, permit)
    discovery.discover(desk, due, lambda: Harvest([], 0))
    board = store.get(discovery.BOARD, due.isoformat())
    assert board["refresh_papers"] is False
    assert board["papers_obtained"] == 0
    assert _arxiv(board["view"])["status"] == "EMPTY"
