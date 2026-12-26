"""From a synthetic publisher listing to the private, unapproved desk."""

import json
from datetime import date, timedelta
from unittest.mock import Mock

import pytest
from test_bulletin_updates import FACTS
from test_discovery_pipeline import CURVE, DATA, RELEASE
from test_early_operations import isolated as isolated
from test_operations import call, mock_services, wake
from test_operations import env as env
from test_operations_cloud import job as job

from pjt03.adapters import models
from pjt03.common.config import Hold, encoded
from pjt03.daily import early, followup, supply
from pjt03.daily.desk import Desk, minute
from pjt03.daily.harvest import HarvestError
from pjt03.operations import discovery, press_intake, worker

DAY = date(2026, 12, 24)
PREVIOUS = DAY - timedelta(days=1)
URL = "https://openai.com/index/fiction/"
TITLE = "検索結果の並べ方の変更を発表"
RAW = "private-fixture-description-must-never-enter-the-model"
FEED = f"""<rss version="2.0"><channel><item>
    <title>Fictional release</title><link>{URL}</link>
    <pubDate>Wed, 23 Dec 2026 01:00:00 GMT</pubDate><category>Product</category>
    <description>{RAW}</description>
    </item></channel></rss>""".encode()


def install(desk, *, day=DAY, feed=FEED, checked=True, owner=True, **changes):
    note = dict(url=URL, product="Example AI", title=TITLE, facts=list(FACTS))
    return press_intake.install(
        desk, day, "openai", feed, [note | changes], checked=checked, owner_approved=owner
    )


@pytest.fixture
def press(job, isolated, monkeypatch):
    desk, _ = job
    desk.clock.at = minute(PREVIOUS, 12)
    calls = mock_services(isolated, monkeypatch)
    send = models.send_once

    def respond(*args, **kwargs):
        assert RAW not in str(args)
        reply = send(*args, **kwargs)
        result = json.loads(reply.body["text"])
        if calls[-1] == "select":
            result.update(evidence=1, condition=2)
        elif calls[-1] == "article":
            assert "basis" in args[1]
            result = dict(basis=[dict(ref=1, quote=FACTS[0])], draft=result)
        elif calls[-1] == "check":
            for claim in result["claims"]:
                claim["evidence"] = [i + 1 for i in claim["evidence"]]
        reply.body["text"] = json.dumps(result, ensure_ascii=False)
        return reply

    monkeypatch.setattr(models, "send_once", respond)
    monkeypatch.setattr("pjt03.daily.jobs.collect", Mock(side_effect=HarvestError("INVALID_FEED")))
    old = encoded(
        dict(DATA, data_through=PREVIOUS.isoformat(), releases=[dict(RELEASE, day="2026-11-01")])
    )
    monkeypatch.setattr(
        discovery, "safe_get", Mock(side_effect=lambda url, *a, **k: {CURVE: old}[url])
    )
    return desk, calls


def nightly(isolated):
    _, clock = isolated
    clock.at = minute(PREVIOUS, 16)
    assert wake(isolated) == "WAITING"
    clock.at = minute(PREVIOUS, 18, 3)
    assert wake(isolated) == "PARTIAL"  # The independent paper feed failed.


def assert_waiting(isolated):
    store, _ = isolated
    (draft,) = call(isolated, "admin/desk")["articles"]
    assert draft["state"] == "READY" and draft["approval_day"] == str(DAY)
    assert draft["url"].rstrip("/") == URL.rstrip("/")
    assert draft["facts"] == [TITLE, *FACTS]
    saved = store.get("NEWS", draft["id"])
    assert RAW not in str(saved)
    rights = saved["release"]["rights"]
    assert "creativecommons.org" not in str(rights) and "CC BY" not in str(rights)
    assert not call(isolated, "v1/news")["items"]
    return draft["id"]


def test_manual_pass_leaves_nightly_run_intact_and_does_not_repeat(press, isolated):
    desk, calls = press
    install(desk)
    assert not calls
    result = worker.execute(*isolated, dict(action="prepare_press", edition=str(DAY)), lane="job")
    assert result["state"] == "DONE"
    assert calls == ["select", "article", "check", "question"]
    eid = assert_waiting(isolated)
    assert not desk.store.get("NIGHT", str(DAY))
    assert not desk.store.get("BULLETINS", str(DAY))
    assert not desk.store.get("NEWS", eid).get("night_pass", {}).get("origin")
    assert press_intake.run(desk, DAY) == {"state": "DUPLICATE"}
    nightly(isolated)
    assert assert_waiting(isolated) == eid
    assert supply.measured(desk.store.get("NIGHT", str(DAY))) == supply.freeze({})
    assert calls == ["select", "article", "check", "question"]


def test_rejects_the_same_link_in_a_later_edition(press):
    desk, calls = press
    install(desk)
    press_intake.run(desk, DAY)
    desk.clock.at = minute(DAY, 12)
    with pytest.raises(Hold, match="DUPLICATE"):
        install(desk, day=DAY + timedelta(days=1), url=URL.rstrip("/"))
    assert calls.count("select") == 1


def test_withdrawal_after_registration_blocks_the_first_model_call(press):
    desk, calls = press
    install(desk)
    binding = desk.store.get("SETUP", "READY")
    binding["press_grants"] = {}
    desk.store.commit(binding)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        press_intake.run(desk, DAY)
    assert not calls and not desk.rows()


@pytest.mark.parametrize("change", ["snapshot", "draft", "grant"])
def test_rewrite_reconstructs_only_the_original_verified_facts(press, change):
    desk, calls = press
    (eid,) = install(desk)
    press_intake.run(desk, DAY)
    desk.clock.at = minute(PREVIOUS, 19)
    draft = desk.store.get("NEWS", eid)
    assert desk.can_return(draft)
    selection, sender = followup._source(desk, DAY, draft)
    assert selection.event.event_id == eid
    assert selection.event.lead.facts == (TITLE, *FACTS)
    assert sender.rights == draft["release"]["rights"]
    reason = "EVIDENCE_CHANGED"
    if change == "snapshot":
        cache = desk.store.get("CACHE", press_intake.PREFIX + str(DAY))
        cache["rows"][0]["row"]["facts"][1] = "別の発表に差し替え"
        desk.store.commit(cache)
    elif change == "draft":
        draft["evidence"]["facts"][1] = "別の発表に差し替え"
    else:
        binding = desk.store.get("SETUP", "READY")
        binding["press_grants"] = {}
        desk.store.commit(binding)
        assert not desk.can_return(draft)
        reason = "PERMISSION_CHANGED"
    with pytest.raises(Hold, match=reason):
        followup._source(desk, DAY, draft)
    assert calls == ["select", "article", "check", "question"]


@pytest.mark.parametrize("outcome", ["approved", "withdrawn", "waiting"])
def test_scheduled_pass_requires_approval_and_live_grant(press, isolated, outcome):
    desk, calls = press
    install(desk)
    nightly(isolated)
    assert calls == ["select", "article", "check", "question"]
    eid = assert_waiting(isolated)
    if outcome != "waiting":
        call(
            isolated,
            "admin/decision",
            dict(
                id=eid,
                version=desk.store.get("NEWS", eid)["revision"],
                action="approve_both",
                confirmed=True,
                reason="架空資料を確認済み",
            ),
        )
    if outcome == "withdrawn":
        binding = desk.store.get("SETUP", "READY")
        binding["press_grants"] = {}
        desk.store.commit(binding)
        assert not call(isolated, "admin/desk")["articles"]
    desk.clock.at = minute(DAY, 7)
    wake(isolated)
    items = call(isolated, "v1/news")["items"]
    if outcome == "approved":
        (article,) = items
        detail = call(isolated, "v1/news/" + article["entry_id"])
        assert detail["sources"][0]["url"].rstrip("/") == URL.rstrip("/")
        assert "OpenAI" in str(detail)
        assert "CC BY" not in str(detail) and RAW not in str(detail)
    else:
        assert not items
    assert calls.count("select") == calls.count("article") == 1


@pytest.mark.parametrize(
    "changes",
    [
        dict(checked=False),
        dict(owner=False),
        dict(url=URL.replace("fiction", "missing")),
        dict(feed=FEED.replace(b"Product", b"Company")),
        dict(feed=FEED.replace(b"23 Dec", b"09 Dec")),
        dict(feed=FEED.replace(b"01:00:00", b"07:00:00")),
        dict(facts=[]),
    ],
)
def test_rejected_input_does_not_create_a_grant_or_call_models(press, changes):
    desk, calls = press
    before = desk.store.get("SETUP", "READY")
    with pytest.raises(Hold):
        install(desk, **changes)
    assert desk.store.get("SETUP", "READY") == before
    assert not calls


def test_fixed_listing_revoke_erases_private_note_and_blocks_reuse(press, isolated, monkeypatch):
    from pjt03.operations import releases

    desk, calls = press
    read = Mock(return_value=press_intake.press.inventory("openai", FEED, product_only=True))
    monkeypatch.setattr(press_intake.press, "read", read)
    install(desk, feed=None)
    read.assert_called_once_with("openai", product_only=True)
    press_intake.run(desk, DAY)
    eid = assert_waiting(isolated)
    releases.revoke(desk, eid, desk.store.get("NEWS", eid)["revision"])
    assert not desk.store.get("SETUP", "READY")["press_grants"]
    assert not desk.store.get("CACHE", "PRESS#" + str(DAY))["rows"]
    assert not call(isolated, "admin/desk")["articles"]
    assert press_intake.run(desk, DAY) == {"state": "DUPLICATE"}
    assert calls.count("select") == 1


def test_job_does_not_accept_a_redispatched_or_supplied_source(press, isolated):
    desk, calls = press
    install(desk)
    for change in (dict(url=URL), dict(edition=str(PREVIOUS))):
        event = dict(action="prepare_press", edition=str(DAY)) | change
        assert worker.execute(*isolated, event, lane="job") == dict(state="INVALID_REQUEST")
    desk.clock.at = minute(PREVIOUS, 15, 50)
    with pytest.raises(Hold, match="WINDOW_CLOSED"):
        press_intake.run(desk, DAY)
    assert not calls
    assert desk.store.get("PRESS", str(DAY))["state"] == "PENDING"


@pytest.mark.parametrize("scenario", ["ok", "unchanged", "tamper", "missing", "withdrawn"])
def test_copy_hold_can_only_resume_from_validated_summary(press, isolated, monkeypatch, scenario):
    desk, calls = press
    send = models.send_once
    long_text = "今回の変更では検索結果の順位を決める仕組みを詳しく説明し、比較の前提となる条件を具体的に示しています。"
    saved = []

    def copied(*args, **kwargs):
        reply = send(*args, **kwargs)
        if calls[-1] == "article":
            payload = json.loads(reply.body["text"])
            saved.append(payload["draft"]["summary"])
            payload["draft"]["summary"] = long_text
            reply.body["text"] = json.dumps(payload, ensure_ascii=False)
        return reply

    monkeypatch.setattr(models, "send_once", copied)
    install(desk, facts=[*FACTS, long_text])
    (row,) = press_intake.run(desk, DAY)["outcomes"]
    assert row["reason"] == "COPY_REVIEW"
    eid = row["event_id"]
    assert calls == ["select", "article"]
    if scenario == "unchanged":
        with pytest.raises(Hold, match="COPY_REVIEW"):
            press_intake.stage_summaries(desk, DAY, {eid: long_text}, checked=True)
        return
    if scenario == "missing":
        monkeypatch.setattr(press_intake.PressCalls, "cached", lambda *a, **k: None)
        with pytest.raises(Hold, match="RECOVERY_UNAVAILABLE"):
            press_intake.stage_summaries(desk, DAY, {eid: saved[0]}, checked=True)
        assert calls == ["select", "article"]
        return
    press_intake.stage_summaries(desk, DAY, {eid: saved[0]}, checked=True)
    with pytest.raises(Hold, match="WINDOW_CLOSED"):
        press_intake.stage_summaries(desk, DAY, {eid: saved[0]}, checked=True)
    cache = "PRESS_EDIT#" + str(DAY)
    if scenario == "tamper":
        item = desk.store.get("CACHE", cache)
        item["summaries"][eid] += "変更しました。"
        desk.store.commit(item)
    elif scenario == "withdrawn":
        binding = desk.store.get("SETUP", "READY")
        binding["press_grants"] = {}
        desk.store.commit(binding)
    if scenario != "ok":
        with pytest.raises(Hold):
            press_intake.run(desk, DAY)
        assert calls == ["select", "article"]
        return
    result = press_intake.run(desk, DAY)
    assert result["outcomes"][0]["status"] == "DRAFT"
    assert calls == ["select", "article", "check", "question"]
    assert "summaries" not in desk.store.get("CACHE", cache)
    assert desk.store.get("NEWS", eid)["state"] == "READY"
    assert desk.store.get("PRESS", str(DAY))["initial_outcomes"] == [row]
    assert press_intake.run(desk, DAY) == {"state": "DUPLICATE"}
    assert not call(isolated, "v1/news")["items"]


@pytest.mark.parametrize(
    "name,url",
    [
        ("github", "https://blog.github.com/changelog/2026-12-23-example/"),
        ("deepmind", "https://deepmind.google/blog/example/"),
        ("anthropic", "https://www.anthropic.com/news/fiction"),
        ("codezine", "https://codezine.jp/article/detail/12345"),
        ("publickey", "https://www.publickey1.jp/blog/26/fake.html"),
    ],
)
def test_synthetic_other_outlets_preserve_attribution(press, isolated, name, url):
    desk, calls = press
    feed = FEED.replace(URL.encode(), url.encode())
    if name == "anthropic":
        feed = b'<article><header><time>Dec 21, 2026</time></header><a href="/news/fiction"><h2>test</h2></a></article>'
    if name == "publickey":
        feed = f'<feed xmlns="http://www.w3.org/2005/Atom"><entry><link href="{url}"/><published>2026-12-23T00:00:00Z</published></entry></feed>'.encode()
    note = dict(url=url, product="Example AI", title=TITLE, facts=list(FACTS))
    if name in press_intake.REPORTS:
        note["issuer"] = "OpenAI"
    press_intake.install(desk, DAY, name, feed, [note], checked=True, owner_approved=True)
    result = press_intake.run(desk, DAY)
    assert result["state"] == "DONE"
    (a,) = call(isolated, "admin/desk")["articles"]
    assert a["state"] == "READY" and a["url"].rstrip("/") == url.rstrip("/")
    assert a["source_kind"] == ("report" if name in press_intake.REPORTS else "official")


def test_press_window_uses_bound_policy_but_keeps_virtual_deadline(press, isolated, monkeypatch):
    from pjt03.operations import manual, shared_io, shared_run
    from pjt03.reader.contract import ApiError

    live, calls = press
    base, real = isolated
    # A different ledger already has a grant. It cannot authorize the replay.
    install(live)
    shared_run.start(base, real, "owner")
    run = manual.current(base, real, "owner")
    store, clock, permit = shared_run.session(run)
    desk = Desk(store, clock, permit)
    day = run.day + timedelta(days=1)
    assert day < early.WEEK_FIRST <= date.fromisoformat(run.marker["policy_day"])
    read = Mock(side_effect=AssertionError("unapproved fetch"))
    monkeypatch.setattr(press_intake.press, "read", read)
    with shared_io.isolated(store, clock, None):
        assert not store.get("SETUP", "READY").get("press_grants")
        assert press_intake.run(desk, day) == {"state": "EMPTY"}
        with pytest.raises(Hold, match="PERMISSION_DENIED"):
            install(desk, day=day, feed=None, owner=False)
        with pytest.raises(Hold, match="PERMISSION_DENIED"):
            press_intake.run(live, DAY)
        clock.at = minute(run.day, 12)
        feed = FEED.replace(b"Wed, 23 Dec", b"Fri, 18 Dec")
        install(desk, day=day, feed=feed)
        assert store.get("PRESS", str(day))["state"] == "PENDING"
        assert not base.get("PRESS", str(day))
        binding = store.get("SETUP", "READY")
        binding["discovery_plan"]["until"] = int(real.now().timestamp() * 1000)
        store.commit(binding)
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            press_intake.run(desk, day)
        binding["discovery_plan"] = base.get("SETUP", "READY")["discovery_plan"]
        store.commit(binding)
        clock.at = minute(day, 6, 45)
        with pytest.raises(Hold, match="WINDOW_CLOSED"):
            press_intake.run(desk, day)
        clock.at = minute(run.day, 12)
        real.at = minute(early.LAST.date(), 7, 15)
        with pytest.raises(ApiError, match="UNAVAILABLE"):
            press_intake.run(desk, day)
    read.assert_not_called()
    assert not calls
    assert base.get("PRESS", str(DAY))["state"] == "PENDING"


def test_press_window_without_replay_uses_edition_date(press):
    desk, calls = press
    desk.clock.at = minute(PREVIOUS - timedelta(days=1), 12)
    with pytest.raises(Hold, match="WINDOW_CLOSED"):
        press_intake.run(desk, PREVIOUS)
    assert not calls


@pytest.mark.parametrize("eligible", [False, True])
def test_press_replay_snapshot_and_one_shot(press, isolated, monkeypatch, eligible):
    from pjt03.operations import manual, shared_io, shared_run

    _, calls = press
    base, real = isolated
    if not eligible:
        real.at = minute(PREVIOUS - timedelta(days=1), 12)
    shared_run.start(base, real, "owner")
    run = manual.current(base, real, "owner")
    store, clock, permit = shared_run.session(run)
    desk = Desk(store, clock, permit)
    day = run.day + timedelta(days=1)
    clock.at = minute(run.day, 12)
    network = Mock(side_effect=AssertionError("network disabled"))
    monkeypatch.setattr("pjt03.discovery.primary.HTTPSConnection", network)
    with shared_io.isolated(store, clock, None):
        with pytest.raises(Hold, match="INVALID_SOURCE" if eligible else "WINDOW_CLOSED"):
            install(desk, day=day, feed=None)
        assert not calls
        network.assert_not_called()
        if eligible:
            feed = FEED.replace(b"Wed, 23 Dec", b"Fri, 18 Dec")
            (eid,) = install(desk, day=day, feed=feed)
            assert press_intake.run(desk, day)["state"] == "DONE"
            assert store.get("NEWS", eid)["state"] == "READY"
            assert press_intake.run(desk, day) == {"state": "DUPLICATE"}
            assert calls == ["select", "article", "check", "question"]
            assert not base.get("NEWS", eid)
