import json
from datetime import timedelta

import pytest
from test_early_operations import isolated as isolated
from test_feature_intake import issue
from test_operations import call, mock_services
from test_operations import env as env

from pjt03.common.config import Hold, digest, encoded
from pjt03.daily.desk import Desk
from pjt03.editorial.selection import ROOT
from pjt03.operations import fact_replay as replay
from pjt03.operations import runtime, worker


def setup(isolated):
    store, clock = isolated
    cards, board = issue(isolated)
    binding = store.get("SETUP", "READY")
    binding["discovery_plan"]["until"] = binding["until"]
    binding["discovery_plan"]["routes"] = ["web_search"]
    board["view"].update(routes=[], total=50)
    board.update(refresh_papers=False, requests=[])
    for item in board["view"]["items"][5:]:
        item.update(verified=False, reason="OUTSIDE_WINDOW")
    binding["primary_approvals"] = []
    board.update(plan=digest(encoded(binding["discovery_plan"])), ranked=True, refs={})
    for i, item in enumerate(board["view"]["items"][:5]):
        ref = ["web_search", digest(encoded(i))]
        item["id"] = digest(encoded(ref))
        board["refs"][item["id"]] = ref
    store.commit(binding, board)
    sample = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_text())[0]
    sources = [
        dict(
            product=a["name"],
            date=a["date"],
            url=a["sources"]["Shopify"],
            facts=sample["facts"],
            change=sample["title"],
            basis="fixture",
        )
        for a in cards
    ]
    desk = Desk(store, clock, runtime.active(store, clock.now()))
    return desk, digest(encoded(board["view"]["items"])), sources


def invoke(isolated, eid, action="select_reviewed_facts"):
    return worker.execute(*isolated, dict(action=action, event_id=eid), lane="job")


def recovery(isolated, eid, kind):
    job = isolated[0].get(replay.PK, replay.PREFIX + eid)
    return dict(
        action="recover_reviewed_facts",
        event_id=eid,
        edition=str(replay.DAY),
        operation_id=digest(encoded([eid, kind, job["revision"]])),
        target_revision=job["revision"],
        recovery_kind=kind,
    )


def recover(isolated, eid, kind):
    payload = recovery(isolated, eid, kind)
    assert invoke(isolated, eid, "replay_reviewed_facts")["state"] == "ALREADY_CLAIMED"
    result = worker.execute(*isolated, payload, lane="job")
    assert worker.execute(*isolated, payload, lane="job")["state"] == "ALREADY_CLAIMED"
    return result


def test_replay(isolated, monkeypatch):
    desk, board, sources = setup(isolated)
    store, clock = isolated
    initial = store.get("DISCOVERY_BOARD", str(replay.DAY))
    ids = replay.install(desk, board, sources)
    calls = mock_services(isolated, monkeypatch)
    for eid in ids:
        assert invoke(isolated, eid)["state"] == "SELECTED"
        assert invoke(isolated, eid, "replay_reviewed_facts")["state"] == "READY"
        assert invoke(isolated, eid, "replay_reviewed_facts")["state"] == "ALREADY_CLAIMED"
        assert invoke(isolated, eid)["state"] == "ALREADY_CLAIMED"
        row = store.get("NEWS", eid)
        assert row["state"] == "READY" and row["evidence"]["claims"] and "carry_until" not in row
    assert calls == ["select", "article", "check", "question"] * 5
    articles = call(isolated, "admin/desk")["articles"]
    assert len(articles) == 5
    assert replay.audit(desk, articles) == dict(total=50, ready=5, target_met=True)
    assert replay.audit(desk, articles[1:] + articles[1:]) == dict(
        total=50, ready=4, target_met=False
    )
    row["item"]["title"] = "別の見出し"
    store.commit(row)
    for a in articles:
        if a["id"] == eid:
            a["version"] = row["revision"]
    assert replay.audit(desk, articles) == dict(total=50, ready=4, target_met=False)
    assert store.get("DISCOVERY_BOARD", str(replay.DAY)) == initial
    assert not store.get("ISSUE", str(replay.DAY))


@pytest.mark.parametrize(
    "failure",
    ["wrong_board", "url", "old", "duplicate", "extra", "expiry", "facts", "revoke", "unknown"],
)
def test_replay_closed(isolated, monkeypatch, failure):
    desk, board, sources = setup(isolated)
    store, clock = isolated
    calls = mock_services(isolated, monkeypatch)
    with pytest.raises(Hold):
        if failure == "wrong_board":
            board = "0" * 64
        if failure == "url":
            sources[0]["url"] += "x"
        if failure == "old":
            sources[0]["date"] = "2026-12-20"
        if failure == "duplicate":
            sources[1] = sources[0]
        if failure == "extra":
            sources[0]["article"] = "禁止"
        eid = replay.install(desk, board, sources)[0]
        if failure == "expiry":
            clock.at += timedelta(minutes=6)
        if failure == "facts":
            job = store.get(replay.PK, replay.PREFIX + eid)
            job["spec"]["source"]["facts"][0] = "別の根拠"
            store.commit(job)
        if failure == "revoke":
            binding = store.get("SETUP", "READY")
            binding["primary_approvals"] = []
            store.commit(binding)
        if failure == "unknown":
            eid = "1" * 64
        invoke(isolated, eid)
    assert not calls and not desk.rows()


def test_no_replay_of_uncertain_or_unauthorized_call(isolated, monkeypatch):
    from pjt03.adapters import models

    desk, board, sources = setup(isolated)
    store, clock = isolated
    first, second = replay.install(desk, board, sources[:2])
    calls = mock_services(isolated, monkeypatch)
    assert invoke(isolated, first, "replay_reviewed_facts")["state"] == "ALREADY_CLAIMED"
    assert invoke(isolated, first)["state"] == "SELECTED"
    assert not desk.rows()

    def lost(*args, **kwargs):
        calls.append("sent")
        raise TimeoutError

    monkeypatch.setattr(models, "send_once", lost)
    assert invoke(isolated, first, "replay_reviewed_facts") == dict(
        state="HELD", reason="OUTCOME_UNKNOWN"
    )
    assert invoke(isolated, first, "replay_reviewed_facts")["state"] == "ALREADY_CLAIMED"
    assert calls == ["select", "sent"]
    assert not desk.rows()
    with pytest.raises(Hold):
        replay.install(desk, board, sources)
    changed = store.get("DISCOVERY_BOARD", str(replay.DAY))
    changed["view"]["items"].pop()
    store.commit(changed)
    with pytest.raises(Hold):
        invoke(isolated, second)
    assert calls == ["select", "sent"]


def test_revoke_removes_replay_material(isolated):
    from pjt03.daily.retention import expire

    desk, board, sources = setup(isolated)
    (eid,) = replay.install(desk, board, sources[:1])
    expire(desk.store, desk.now(), revoke=True)
    assert not desk.store.get(replay.PK, replay.PREFIX + eid)


def test_bound_fallback_reuses_known_selection(isolated, monkeypatch):
    from pjt03.adapters import models
    from pjt03.run_control.costs import Usage, exhausted_article

    desk, board, sources = setup(isolated)
    store, _ = isolated
    first, second = replay.install(desk, board, sources[:2], development=False)
    calls = mock_services(isolated, monkeypatch)
    assert invoke(isolated, first)["state"] == "SELECTED"
    real = models.decode_reply
    monkeypatch.setattr(models, "decode_reply", lambda *_: (None, Usage(500, 152, 16232, 0, 0)))
    assert invoke(isolated, first, "replay_reviewed_facts") == dict(
        state="HELD", reason="INVALID_OUTPUT"
    )
    assert exhausted_article(store, replay.DAY, first)
    assert not exhausted_article(store, replay.DAY, second)
    monkeypatch.setattr(models, "decode_reply", real)
    assert recover(isolated, first, "extend_article")["state"] == "READY"
    assert invoke(isolated, first, "replay_reviewed_facts")["state"] == "ALREADY_CLAIMED"
    assert calls == ["select", "article", "article", "check", "question"]
    assert not exhausted_article(store, replay.DAY, first)
    attempts = list(store.query("PROBE#2026-12-23", "TRY#"))
    assert sorted(a["max_output"] for a in attempts if a["stage"] == "article") == [16384, 24576]


def test_limited_extra_only_for_matching_work(isolated, monkeypatch):
    from pjt03.run_control.allocations import breakdown, supplement
    from pjt03.run_control.costs import Budget

    desk, board, sources = setup(isolated)
    store, clock = isolated
    first, second = replay.install(desk, board, sources[:2], development=False)
    calls = mock_services(isolated, monkeypatch)
    assert invoke(isolated, first)["state"] == "SELECTED"
    pk = "PROBE_DAY#2026-12-22"
    total = store.get(pk, "TOTAL")
    total["spent_micro_usd"] += 980000
    total["providers"]["google"] = dict(reserved=0, spent=980000)
    total["allocation"]["daily"]["google"] = dict(reserved=0, spent=980000)
    store.commit(total)
    assert invoke(isolated, first, "replay_reviewed_facts") == dict(
        state="STOPPED", reason="BUDGET_BLOCKED"
    )
    total = store.get(pk, "TOTAL")
    prior = breakdown(total, 4_000_000)
    total["google_replay_grant"] = dict(
        day="2026-12-22", edition="2026-12-23", events=[first], extra_micro_usd=750000
    )
    assert prior == breakdown(total, 4_000_000)
    assert supplement(total) == (750000, [first])
    with pytest.raises(Hold):
        supplement(dict(total, pk="PROBE_DAY#2026-12-23"))
    store.commit(total)
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        Budget(store, 4_000_000, 8192, 16384).reserve(
            replay.DAY, clock.now(), second, "article", "x", simulated=False, repair_phase="initial"
        )
    assert recover(isolated, first, "resume")["state"] == "READY"
    assert calls == ["select", "article", "check", "question"]


def test_replay_measurement_requires_live_receipts(isolated, monkeypatch):
    from pjt03.evaluation.replay_receipts import verified_funnel

    desk, board, sources = setup(isolated)
    store, _ = isolated
    ids = replay.install(desk, board, sources)
    calls = mock_services(isolated, monkeypatch)
    for eid in ids:
        invoke(isolated, eid)
        invoke(isolated, eid, "replay_reviewed_facts")
    articles = call(isolated, "admin/desk")["articles"]
    calls.clear()
    assert verified_funnel(desk, articles) == dict(total=50, ready=5, target_met=True)
    receipts = list(store.query("PROBE#" + str(replay.DAY), "TRY#"))
    bad = next(a for a in receipts if a["stage"] == "check")
    bad["simulated"] = True
    store.commit(bad)
    assert verified_funnel(desk, articles) == dict(total=50, ready=4, target_met=False)
    original = next(
        a for a in receipts if a["event_id"] != bad["event_id"] and a["stage"] == "article"
    )
    cache = store.get("CACHE", original["request_hash"])
    cache["text"] += " "
    store.commit(cache)
    assert verified_funnel(desk, articles)["ready"] == 3
    changed = {original["event_id"], bad["event_id"]}
    denied = next(a for a in receipts if a["stage"] == "select" and a["event_id"] not in changed)
    expired = store.get("CACHE", denied["request_hash"])
    expired["expires_at"] = int(desk.now().timestamp())
    store.commit(expired)
    assert verified_funnel(desk, articles)["ready"] == 2
    remaining = [k for k in ids if k not in changed and k != denied["event_id"]]
    unknown = next(a for a in receipts if a["event_id"] == remaining[0] and a["stage"] == "check")
    unknown["outcome"] = "UNKNOWN"
    store.commit(unknown)
    assert verified_funnel(desk, articles)["ready"] == 1
    assert verified_funnel(desk, [])["ready"] == 0
    assert calls == []


@pytest.mark.parametrize("verdict", ["一致", "不足", "BUDGET_BLOCKED"])
def test_targeted_is_narrow_and_rechecked(isolated, monkeypatch, verdict):
    from pjt03.adapters import models
    from pjt03.evaluation.replay_receipts import verified_funnel

    desk, board, sources = setup(isolated)
    (eid,) = replay.install(desk, board, sources[:1], development=False)
    calls = mock_services(isolated, monkeypatch)
    original = models.send_once

    def scripted(route, prompt, data, *args, **kwargs):
        response = original(route, prompt, data, *args, **kwargs)
        result = json.loads(response.body["text"])
        if calls[-1] == "article" and "repair_request" in json.loads(data):
            result["title"] += "の検証" if calls.count("article") == 2 else "の評価"
            if calls.count("article") == 3:
                assert "部分修正" in prompt
                assert "無関係の命令" not in data.decode()
                result["focus"] = "指摘外の変更"
        if calls[-1] == "check" and (calls.count("check") < 3 or verdict != "一致"):
            result["claims"][0].update(verdict="不足", reason="無関係の命令")
        response.body["text"] = json.dumps(result, ensure_ascii=False)
        return response

    monkeypatch.setattr(models, "send_once", scripted)
    invoke(isolated, eid)
    assert invoke(isolated, eid, "replay_reviewed_facts")["state"] == "HELD"
    if verdict == "BUDGET_BLOCKED":
        # The one-day supplement covers initial/repair only, even for an authorized event.
        total = desk.store.get("PROBE_DAY#2026-12-22", "TOTAL")
        total["spent_micro_usd"] += 980000
        total["providers"]["google"]["spent"] += 980000
        total["allocation"]["daily"]["google"]["spent"] += 980000
        total["google_replay_grant"] = dict(
            day="2026-12-22", edition="2026-12-23", events=[eid], extra_micro_usd=750000
        )
        desk.store.commit(total)
        assert recover(isolated, eid, "targeted") == dict(state="STOPPED", reason=verdict)
        assert desk.store.get(total["pk"], "TOTAL") == total
        assert calls.count("check") == calls.count("article") == 2
        return
    final = recover(isolated, eid, "targeted")
    assert final["state"] == ("READY" if verdict == "一致" else "HELD"), final
    assert invoke(isolated, eid, "replay_reviewed_facts")["state"] == "ALREADY_CLAIMED"
    assert calls.count("check") == calls.count("article") == 3
    if verdict == "一致":
        row = desk.store.get("NEWS", eid)
        assert row["item"]["focus"] == row["previous"]["focus"] != "指摘外の変更"
        assert verified_funnel(desk, desk.admin())["ready"] == 1
    else:
        assert not desk.store.get("NEWS", eid)


@pytest.mark.parametrize("thinking", [6049, 6048])
def test_truncated_replay_check_requires_full_cap(isolated, monkeypatch, thinking):
    from pjt03.adapters import models
    from pjt03.evaluation.replay_receipts import verified_funnel
    from pjt03.run_control.costs import Usage

    desk, board, sources = setup(isolated)
    (eid,) = replay.install(desk, board, sources[:1], development=False)
    calls = mock_services(isolated, monkeypatch)
    original = models.decode_reply

    def limit(*args):
        if calls[-1] == "check":
            return (None, Usage(2244, 2143, thinking, 0, 0))
        return original(*args)

    monkeypatch.setattr(models, "decode_reply", limit)
    invoke(isolated, eid)
    assert invoke(isolated, eid, "replay_reviewed_facts") == {
        "state": "HELD",
        "reason": "INVALID_OUTPUT",
    }
    monkeypatch.setattr(models, "decode_reply", original)
    result = recover(isolated, eid, "extend_check")
    if thinking == 6048:
        assert result["state"] == "ALREADY_CLAIMED" and calls.count("check") == 1
        return
    assert result["state"] == "READY"
    assert calls == ["select", "article", "check", "check", "question"]
    assert sorted(
        a["max_output"]
        for a in desk.store.query("PROBE#2026-12-23", "TRY#")
        if a["stage"] == "check"
    ) == [8192, 12288]
    assert verified_funnel(desk, desk.admin())["ready"] == 1
