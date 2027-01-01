"""Only in-memory publisher pages, fake transports and the existing local ledger fixture."""

import json
from unittest.mock import Mock

import pytest
from test_bulletin_updates import DAY, NOW, REGISTERED, URL, atom, register, rss
from test_early_operations import isolated as isolated
from test_official_fulltext import DOC, page
from test_operations import env as env
from test_operations_cloud import job as job

from pjt03.common.clock import millis
from pjt03.common.config import Hold
from pjt03.daily.desk import _evidence_sources, _lead_facts_binding, _view
from pjt03.daily.followup import _source
from pjt03.discovery import bulletins
from pjt03.operations import bulletin_updates as updates
from pjt03.operations import discovery, fulltext, owner_window
from pjt03.operations.releases import allowed

SELECTION = dict(
    primary=4,
    relation="実践",
    strength="中",
    reason="検索の条件を比較。",
    evidence=1,
    condition=None,
    deadline=None,
    deadline_evidence=None,
    proximity=None,
)


def setup(desk, name="workers", *, url=None, enabled=True, **changes):
    desk.clock.at = REGISTERED
    binding = register(desk, name)
    raw = atom() if name == "gcp" else rss()
    if name == "gateway":
        raw = rss(product="AI Gateway")
    if name == "kubernetes":
        raw = rss(url=bulletins.K8S + "2026/12/23/fiction/")
    notice = bulletins.read(name, raw)[0]
    item = binding["bulletin_grants"][name]
    _, _, event = updates._event(item, DAY, notice)
    if enabled:
        cfg = dict(
            basis="fixture",
            owner_approved=True,
            checked=True,
            version=event.lead.version,
            event_id=event.event_id,
            url=url or (DOC if name == "gcp" else event.lead.url),
            **{k + "_until": binding["until"] for k in ("fetch", "store", "ai", "publish")},
        )
        fulltext.register(binding, name, now=REGISTERED, **(cfg | changes))
        desk.store.commit(binding)
    desk.clock.at = NOW
    return raw


def collect(desk, raw):
    binding = desk.store.get("SETUP", "READY")
    journal = discovery._journal(
        desk.store, desk.clock, DAY, desk.permit, binding["discovery_plan"]
    )
    journal.runs.get = Mock(return_value=raw)
    (event,), senders, _ = updates.collect(desk, DAY, journal, [])
    return event, senders[event.event_id]


@pytest.mark.parametrize("name", ["workers", "gateway", "kubernetes", "gcp"])
def test_prepare_only_after_selection_and_resume(job, monkeypatch, name):
    desk, _ = job
    raw = setup(desk, name)
    marker = "Only the selected page contains this final condition."
    get = Mock(
        return_value=page(
            "<p>" + marker + "</p>",
            {"gcp": "devsite-article-body", "kubernetes": "td-content"}.get(
                name, "sl-markdown-content"
            ),
        )
    )
    monkeypatch.setattr(discovery, "safe_get", get)
    event, sender = collect(desk, raw)
    assert marker not in sender.request(event, "select", {})[1].decode()
    get.assert_not_called()
    expanded = fulltext.prepare(sender, event)
    url = DOC if name == "gcp" else event.lead.url
    get.assert_called_once_with(url, (url,), kind="page")
    story = expanded.lead
    assert story.version != event.lead.version and story.facts == (*event.lead.facts, marker)
    assert sender.rights["version"] == story.version
    base = fulltext.original(sender.rights)
    assert base["version"] == event.lead.version
    facts = list(story.facts)
    row = dict(
        sk=event.event_id,
        release=dict(rights=sender.rights, version=story.version),
        grant=desk.permit.grant,
        due=str(DAY),
        review_until=base["review_until"],
        selection=SELECTION,
        item=dict(url=story.url, source="Official"),
        evidence=dict(source_version=story.version, original_title=story.title, facts=facts),
        revision=1,
        state="READY",
        with_question=False,
    )
    assert desk._usable(row)
    assert not desk._usable(
        dict(
            row,
            release=dict(row["release"], version="other"),
            evidence=dict(source_version="other"),
        )
    )
    with pytest.raises(Hold, match="EVIDENCE_REQUIRED"):
        desk.enqueue(DAY, event, {}, release=dict(rights=base, version=event.lead.version))
    sel, restored = _source(desk, DAY, row)
    assert sel.event == expanded and restored.rights == sender.rights
    again, handler = collect(desk, raw)
    assert fulltext.prepare(handler, again) == expanded and get.call_count == 1
    view = _view(row)
    row["lead_facts_binding"] = _lead_facts_binding(
        "Official", story.url, facts, story.version, story.title
    )
    refs = _evidence_sources(row, dict(view, **row["evidence"]))
    if name == "gcp":
        assert [r["url"] for r in view["sources"]] == [story.url, DOC]
        assert [r["fact_indices"] for r in refs] == [[0, 1], [2]]
    else:
        assert len(refs) == 1 and refs[0]["fact_indices"] == [0, 1, 2, 3]
    receipt = desk.store.get("CACHE", fulltext._key(base))
    receipt["body"] = ["altered"]
    desk.store.commit(receipt)
    with pytest.raises(Hold, match="EVIDENCE_CHANGED"):
        _source(desk, DAY, row)
    assert get.call_count == 1


@pytest.mark.parametrize(
    "mode",
    [
        "absent",
        "expired_fetch",
        "expired_ai",
        "short_store",
        "other_post",
        "revoked",
        "error",
        "malformed",
        "withdraw",
    ],
)
def test_grant_and_get_boundaries(job, monkeypatch, mode):
    desk, _ = job
    opts = {
        "expired_fetch": dict(fetch_until=millis(NOW)),
        "expired_ai": dict(ai_until=millis(NOW)),
        "short_store": dict(store_until=millis(NOW) + 60000),
        "other_post": dict(url=URL.replace("orchid", "violet")),
    }
    raw = setup(desk, enabled=mode != "absent", **opts.get(mode, {}))
    event, sender = collect(desk, raw)

    def revoke():
        binding = desk.store.get("SETUP", "READY")
        binding.pop("fulltext_grants")
        desk.store.commit(binding)
        assert not allowed(binding, sender.rights, NOW)

    def fetch(*a, **kw):
        if mode == "withdraw":
            revoke()
        if mode == "error":
            raise OSError
        return b"bad" if mode == "malformed" else page("Example article.")

    get = Mock(side_effect=fetch)
    monkeypatch.setattr(discovery, "safe_get", get)
    if mode == "absent":
        assert fulltext.prepare(sender, event) is event
    else:
        if mode == "revoked":
            revoke()
        for _ in range(2):
            with pytest.raises(Hold):
                fulltext.prepare(sender, event)
        with pytest.raises(Hold):
            sender(event, "article")
    assert get.call_count == int(mode in ("error", "malformed", "withdraw"))


@pytest.mark.parametrize(
    "url",
    [
        DOC.replace("https:", "http:"),
        DOC.replace(".com/", ".com.evil.invalid/"),
        DOC.replace(".com/", ".com@evil.invalid/"),
        DOC + "/../other",
        DOC + "?a",
        DOC + "#id",
        DOC + "%2f",
        "https://docs.cloud.google.com/release-notes",
        URL,
    ],
)
def test_exact_official_scope(url):
    assert not fulltext._url("gcp", url)


@pytest.mark.parametrize(
    "key", ["fetch_until", "ai_until", "publish_until", "store_until", "checked", "owner_approved"]
)
def test_four_explicit_deadlines_and_approval_required(job, key):
    with pytest.raises(Hold, match="INVALID_PERMISSION"):
        setup(job[0], **{key: False})


@pytest.mark.parametrize("mode", ["ok", "large", "bad", "skip", "cancel"])
def test_night_runs_with_dynamic_reservations(job, isolated, monkeypatch, mode):
    from test_bulletin_updates import CURVE, DATA, FACTS, RELEASE, WORKERS, YESTERDAY
    from test_operations import call, mock_services, wake
    from test_six_articles import script

    from pjt03.adapters import models
    from pjt03.common.config import encoded
    from pjt03.daily.harvest import HarvestError
    from pjt03.run_control.costs import Budget

    desk, _ = job
    raw = setup(desk)
    calls = mock_services(isolated, monkeypatch, legacy=False)
    script(monkeypatch, calls)
    monkeypatch.setattr("pjt03.daily.jobs.collect", Mock(side_effect=HarvestError("INVALID_FEED")))
    old = encoded(
        dict(DATA, data_through=YESTERDAY.isoformat(), releases=[dict(RELEASE, day="2026-11-01")])
    )
    get = Mock(
        side_effect=lambda url, *a, **kw: {
            CURVE: old,
            WORKERS: raw,
            URL: b"no body"
            if mode == "bad"
            else page("<p>" + "body " * (35980 if mode == "large" else 3180) + " END.</p>"),
        }[url]
    )
    monkeypatch.setattr(discovery, "safe_get", get)
    send = models.send_once
    requests = {}

    def respond(route, prompt, data, out, **kwargs):
        wire = send(route, prompt, data, out, **kwargs)
        stage = calls[-1]
        payload = json.loads(data)
        requests[stage] = payload["source_data"]
        result = json.loads(wire.body["text"])
        if stage == "select":
            assert get.call_args_list[-1].args[0] != URL
            result.update(evidence=1, condition=2)
            if mode == "skip":
                result = {k: None for k in SELECTION}
                result.update(strength="該当なし", proximity="低", reason="対象外。")
        else:
            assert "END." in data.decode()
            (attempt,) = [
                a for a in desk.store.query("PROBE#" + str(DAY), "TRY#") if a["stage"] == stage
            ]
            size = models.request_bytes(route, prompt, data, out, stage=kwargs.get("stage")) + 512
            assert attempt["status"] == "RESERVED" and 16000 < size < 180000
            assert attempt["reserved_micro_usd"] == route.micros(size, out)
            if stage == "article":
                result = dict(basis=[dict(ref=1, quote=FACTS[0])], draft=result)
        wire.body["text"] = json.dumps(result, ensure_ascii=False)
        return wire

    monkeypatch.setattr(models, "send_once", respond)
    if mode == "cancel":
        reserve = Budget.reserve

        def revoke(self, *a, **kw):
            ticket = reserve(self, *a, **kw)
            if "select" in calls:
                binding = desk.store.get("SETUP", "READY")
                binding.pop("fulltext_grants")
                desk.store.commit(binding)
            return ticket

        monkeypatch.setattr(Budget, "reserve", revoke)
    desk.clock.at = REGISTERED
    assert wake(isolated) == "WAITING"
    desk.clock.at = NOW
    assert wake(isolated) == "PARTIAL"
    assert sum(c.args[0] == URL for c in get.call_args_list) == int(mode != "skip")
    assert "END." not in str(requests["select"])
    if mode != "ok":
        assert calls == ["select"]
        assert not call(isolated, "admin/desk")["articles"]
        attempts = list(desk.store.query("PROBE#" + str(DAY), "TRY#"))
        assert len(attempts) == (2 if mode == "cancel" else 1)
        if mode == "cancel":
            assert {r["outcome"] for r in attempts} == {"DONE", "CANCELLED"}
        return
    assert calls == ["select", "article", "check"]
    (item,) = call(isolated, "admin/desk")["articles"]
    assert item["state"] == "READY"
    assert item["article_format"] == "six"
    assert not item.get("question") and "question_issue" not in item
    assert requests["article"]["version"] == requests["check"]["version"] == item["source_version"]
    assert item["source_version"] != requests["select"]["version"]
    assert requests["article"]["facts"] == item["facts"]
    from pjt03.editorial.units import check_input, split_source

    assert requests["check"]["facts"] == check_input(split_source(item["facts"]), [])["facts"]


@pytest.mark.parametrize("mode", ["version", "url", "missing", "publish", "unreviewed"])
def test_mismatched_google_registration_stops_before_selection(job, monkeypatch, mode):
    desk, _ = job
    opts = {"version": dict(version="a" * 64), "publish": dict(publish_until=millis(NOW))}
    raw = setup(desk, "gcp", **opts.get(mode, {}))
    binding = desk.store.get("SETUP", "READY")
    if mode in ("url", "missing", "unreviewed"):
        (rule,) = binding["fulltext_grants"].values()
        if mode == "url":
            rule["url"] = DOC + "2"
        if mode == "missing":
            del rule["ai"]
        if mode == "unreviewed":
            rule.clear()
        desk.store.commit(binding)
    journal = discovery._journal(
        desk.store, desk.clock, DAY, desk.permit, binding["discovery_plan"]
    )
    journal.runs.get = Mock(return_value=raw)
    events, senders, counts = updates.collect(desk, DAY, journal, [])
    assert not events and not senders and counts == {"gcp": -1}
    assert journal.runs.get.call_count == 1


def test_fulltext_refill_reuses_snapshot_after_pause(job, monkeypatch):
    from pjt03.daily import followup
    from pjt03.daily.calls import Pause

    desk, _ = job
    event, sender = collect(desk, setup(desk))
    get = Mock(return_value=page("The final paragraph."))
    monkeypatch.setattr(discovery, "safe_get", get)
    eid = event.event_id
    followup.save_spares(
        desk,
        DAY,
        [dict(event_id=eid, status="DEFERRED", rank=1, selection=SELECTION)],
        {eid: event},
        {eid: sender},
    )
    seen = []

    def generate(sel, draft, *args, **kwargs):
        seen.append(sel.event.lead)
        assert sel.event.lead.facts[-1] == "The final paragraph."
        if len(seen) == 1:
            raise Pause("TIME_SLICE")
        draft.update(status="HELD", reason="INVALID_OUTPUT")

    monkeypatch.setattr(followup, "generate_selected", generate)
    rows = [dict(state="REJECTED", due=str(DAY))]
    assert followup._refill(desk, DAY, rows)["state"] == "WAITING"
    desk.clock.advance(901)
    assert followup._refill(desk, DAY, rows)["state"] == "DONE"
    assert seen[0] == seen[1] and get.call_count == 1


def test_input_boundary_includes_escaped_body_and_format(monkeypatch):
    from pjt03.daily import calls
    from pjt03.run_control.costs import SOL

    monkeypatch.setattr(calls, "openai_editorial", lambda: True)

    def size(body):
        return calls._fulltext_size(SOL, "article", "JSON形式", body, 16384)

    n = 180000 - size(b'""')
    assert size(b'"' + b"a" * n + b'"') == 180000
    with pytest.raises(Hold, match="INPUT_TOO_LARGE"):
        size(b'"' + b"a" * (n + 1) + b'"')


def test_no_registration_for_digital_agency_or_arxiv():
    assert not fulltext._url("digital", "https://www.digital.go.jp/news/test")
    assert not fulltext._url("arxiv", "https://arxiv.org/abs/2601.99999")


@pytest.mark.parametrize(
    "prefix",
    [
        "gemini/platform",
        "gemini/data-agents",
        "kubernetes-engine/ai-ml",
        "model-armor",
        "agent-registry",
    ],
)
def test_document_prefix_requires_exact_path_and_host(prefix):
    root = "https://docs.cloud.google.com/" + prefix
    for suffix in ("/x", "/Intro_1/sub-page/"):
        assert fulltext._url("gcp", root + suffix)
    for suffix in ("", "/", "2/x", "//x", "/./x", "/a.b", "/a%2Fb", "/x?y", "/x#y"):
        assert not fulltext._url("gcp", root + suffix)
    for other in ("cloud.google.com", "docs.cloud.google.com.invalid", "docs.cloud.google.com:443"):
        assert not fulltext._url("gcp", root.replace("docs.cloud.google.com", other) + "/x")


@pytest.mark.parametrize("mode", ["ok", "redirect", "declared", "streamed", "unregistered"])
def test_google_document_through_single_hop_client(job, monkeypatch, mode):
    from email.message import Message
    from unittest.mock import MagicMock

    from pjt03.discovery import primary

    desk, _ = job
    path = "/gemini/platform/fixture"
    url = "https://docs.cloud.google.com" + path
    raw = setup(desk, "gcp", url=url, enabled=mode != "unregistered")
    factory = MagicMock()
    monkeypatch.setattr(primary, "HTTPSConnection", factory)
    conn = factory.return_value
    response = conn.getresponse.return_value.__enter__.return_value
    response.status = 302 if mode == "redirect" else 200
    response.headers = Message()
    response.headers["Content-Type"] = "text/html"
    response.headers["Location"] = DOC
    assert primary.MAX_RSS_BYTES == 4 * 1024 * 1024
    overflow = primary.MAX_RSS_BYTES + 1
    response.length = overflow if mode == "declared" else 0
    response.read.return_value = (
        b" " * overflow if mode == "streamed" else page("<p>Example.</p>", "devsite-article-body")
    )
    event, sender = collect(desk, raw)
    if mode == "unregistered":
        assert fulltext.prepare(sender, event) is event
        factory.assert_not_called()
        return
    if mode == "ok":
        assert fulltext.prepare(sender, event).lead.facts[-1] == "Example."
    else:
        with pytest.raises(Hold, match="EVIDENCE_REQUIRED"):
            fulltext.prepare(sender, event)
    assert factory.call_count == 1 and factory.call_args.args == ("docs.cloud.google.com",)
    assert conn._create_connection is primary._public_socket
    assert conn.request.call_count == 1 and conn.request.call_args.args == ("GET", path)
    if mode in ("ok", "streamed"):
        response.read.assert_called_once_with(overflow)
    else:
        response.read.assert_not_called()


@pytest.mark.parametrize("scope", ["fetch", "ai", "publish", "save", "restore"])
def test_simulated_day_cannot_extend_document_deadlines(job, monkeypatch, scope):
    from datetime import timedelta
    from types import SimpleNamespace

    desk, _ = job
    deadline = NOW + timedelta(hours=1)
    opts = {scope + "_until": millis(deadline)} if scope in ("fetch", "publish", "ai") else {}
    if scope in ("save", "restore"):
        opts["ai_until"] = millis(deadline)
    raw = setup(desk, **opts)
    event, sender = collect(desk, raw)
    wall = Mock()
    wall.now.return_value = NOW if scope in ("save", "restore") else deadline
    monkeypatch.setattr(desk.store, "run", SimpleNamespace(clock=wall), raising=False)

    def get(*args, **kwargs):
        if scope == "save":
            wall.now.return_value = deadline
        return page("<p>Example condition.</p>")

    fetch = Mock(side_effect=get)
    monkeypatch.setattr(discovery, "safe_get", fetch)
    if scope == "restore":
        from copy import copy

        resumed = copy(sender)
        expanded = fulltext.prepare(sender, event)
        wall.now.return_value = deadline
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            sender.validate(expanded, NOW)
        with pytest.raises(Hold):
            fulltext.prepare(resumed, event, restore=sender.rights)
    else:
        with pytest.raises(Hold):
            fulltext.prepare(sender, event)
    assert fetch.call_count == int(scope in ("save", "restore"))


def test_rights_end_with_the_permission_to_store():
    rights = dict(event="e" * 64, until=2_000)
    fulltext.bind(dict(fulltext_grants={"e" * 64: dict(key="k", store=1_000)}), rights)
    assert rights["document"] == "k" and rights["until"] == 1_000


def test_shared_article_expires_even_when_edition_clock_is_stopped(job, monkeypatch):
    from datetime import timedelta
    from types import SimpleNamespace

    desk, _ = job
    deadline = NOW + timedelta(hours=1)
    event, sender = collect(desk, setup(desk, publish_until=millis(deadline)))
    monkeypatch.setattr(discovery, "safe_get", Mock(return_value=page("<p>Example.</p>")))
    story = fulltext.prepare(sender, event).lead
    row = dict(
        sk=event.event_id,
        release=dict(rights=sender.rights, version=story.version),
        due=str(DAY),
        review_until=sender.rights["review_until"],
        evidence=dict(source_version=story.version),
    )
    wall = Mock()
    monkeypatch.setattr(desk.store, "run", SimpleNamespace(clock=wall), raising=False)
    monkeypatch.setattr(owner_window, "window", lambda store: store)
    row["retention_until"] = int(deadline.timestamp()) + 60
    wall.now.return_value = deadline - timedelta(milliseconds=1)
    assert desk._usable(row)
    wall.now.return_value = deadline
    assert not desk._usable(row)
