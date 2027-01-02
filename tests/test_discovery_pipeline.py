"""F01, F02 and F08. Simulated day with real ledger calls and no network."""

from dataclasses import replace
from datetime import date, datetime, timedelta
from unittest.mock import Mock

import pytest
from moto import mock_aws

from pjt03.adapters.dynamo import Store
from pjt03.adapters.dynamo import test_client as fixture_client
from pjt03.adapters.models import WireReply
from pjt03.collection.materials import ALLOWED_LIVE_FEED_URL
from pjt03.common.clock import JST, FixtureClock, millis
from pjt03.common.config import Hold, OperationsLedger, Source, digest, encoded
from pjt03.daily.harvest import Harvest
from pjt03.daily.scope import source_event
from pjt03.discovery.parsers import citations, durability, hub
from pjt03.discovery.pipeline import Approval, Journal, reference
from pjt03.discovery.primary import Primary
from pjt03.discovery.runs import CURVE, HUB, Policy, Runs
from pjt03.discovery.search import ROUTE, Search, SearchPolicy
from pjt03.editorial.events import Announcement, Event, Story
from pjt03.editorial.selection import Selection, priority

NOW = datetime(2027, 2, 7, 18, tzinfo=JST)
DAY = date(2027, 2, 8)
UNTIL = millis(NOW + timedelta(days=7))
URL = "https://lab.example.org/models/rain-1"
FEED = "https://lab.example.org/rss"
PAPER = "https://arxiv.org/abs/2702.00001v1"
XML = f"""<rss version="2.0"><channel><item><link>{URL}</link>
<title>Rain 1.0</title><pubDate>Sun, 07 Feb 2027 05:00:00 GMT</pubDate>
<description>Official fact.</description></item></channel></rss>""".encode()
RELEASE = dict(
    id="lab-rain",
    date="Feb 2027",
    lab="Example",
    model="Rain 1.0",
    source=URL,
    sourcing="primary",
    note="not evidence",
    tags=[],
    frontier=False,
    day="2027-02-07",
)
DATA = dict(
    data_through="2027-02-07",
    license="CC BY 4.0 · example",
    cite_as="Example Chart",
    url="https://example.org/",
    title="News",
    releases=[RELEASE],
)
MODELS = [dict(id="Example/Rain", sha="abc", createdAt="2027-02-06T13:00:00Z")]
POLICIES = tuple(
    Policy(route, "policy-v1", UNTIL, 10) for route in ("durability", "hf_hub", "web_search")
)
SOURCE = Source(
    "example",
    FEED,
    enabled=True,
    allow_fetch=True,
    allow_metadata=True,
    allow_description_hash=True,
    allow_model_input=True,
    expires_at=UNTIL,
    reviewed_on="2027-02-07",
    min_interval_s=30,
    policy_id="rss-v1",
)
PRIMARY = Primary(SOURCE, Announcement("Example", "Rain", NOW.date(), "1.0", "release", URL))


def reply():
    annotations = [
        dict(type="url_citation", url=url, title="Cited", start_index=0, end_index=1)
        for url in (URL, PAPER)
    ]
    return dict(
        status="completed",
        model=ROUTE.model,
        usage=dict(
            input_tokens=100,
            output_tokens=20,
            input_tokens_details={"cached_tokens": 0},
            output_tokens_details={"reasoning_tokens": 10},
        ),
        output=[
            dict(type="web_search_call", status="completed", action={"type": "search"}),
            dict(
                type="message",
                role="assistant",
                content=[
                    dict(
                        type="output_text",
                        text="Do not store search reply",
                        annotations=annotations,
                    )
                ],
            ),
        ],
    )


APPROVAL = Approval(
    PRIMARY,
    tuple(
        map(reference, [durability(DATA)[1][0], hub(MODELS, "createdAt")[0], citations(reply())[0]])
    ),
)


def papers(*args, **kwargs):
    assert kwargs["purpose"] == "daily"
    source = replace(
        SOURCE,
        source_id="arxiv_cs_cl",
        feed_url=ALLOWED_LIVE_FEED_URL,
        policy_id="arxiv-cs-cl-daily-v1",
    )
    story = Story(
        PAPER,
        "Paper",
        millis(NOW),
        "2702.00001v1",
        ("Abstract",),
        Announcement("arxiv", "Paper", NOW.date(), "v1", "study", PAPER),
        source,
        digest(b"Abstract"),
    )
    return Harvest([Event(source_event(PAPER), (story,))], 0)


@pytest.fixture
def journal():
    with mock_aws():
        client = fixture_client()
        client.create_table(
            TableName=OperationsLedger.table,
            KeySchema=[
                dict(AttributeName="pk", KeyType="HASH"),
                dict(AttributeName="sk", KeyType="RANGE"),
            ],
            AttributeDefinitions=[dict(AttributeName=k, AttributeType="S") for k in ("pk", "sk")],
            BillingMode="PAY_PER_REQUEST",
        )
        store = Store(client, OperationsLedger())
        clock = FixtureClock(NOW)
        sp = SearchPolicy(max_inputs=10000, until=UNTIL, bounds_verified=True)
        store.commit(
            dict(
                pk="SETUP",
                sk="READY",
                purpose="daily",
                grant="g",
                until=UNTIL,
                limit=550000,
                discovery={p.route: p.fingerprint for p in POLICIES},
                web_search=sp.fingerprint,
                primary_approvals=[APPROVAL.fingerprint],
            )
        )
        answers = {
            CURVE: encoded(DATA),
            FEED: XML,
            **{HUB.format(k): encoded(MODELS) for k in ("createdAt", "trendingScore")},
        }
        get = Mock(side_effect=lambda url, allowed, **kwargs: answers[url])
        search = Search(
            store,
            clock,
            DAY,
            "g",
            550000,
            Mock(return_value="key"),
            policy=sp,
            send=Mock(return_value=WireReply(200, reply())),
            budget_purpose="daily",
        )
        permit = Mock(purpose="daily", grant="g", excluded=frozenset(), until=UNTIL)
        yield Journal(Runs(store, clock, DAY, "g", get, search), permit, POLICIES)


def test_all_routes(journal):
    batch = journal.prepare([APPROVAL], load_papers=papers)
    assert [r.status for r in batch.results] == ["DONE"] * 6
    assert sum(r.new for r in batch.results) == 4
    paper, release = batch.events
    assert release.routes == ("durability", "hf_hub", "web_search")
    assert release.lead.facts == ("Official fact.",)
    assert paper.routes == ("arxiv", "web_search")
    assert not batch.held
    runs = journal.runs
    assert runs.get.call_count == 4 and runs.search.send.call_count == 2
    for r in batch.results[:-1]:
        rows = list(runs.store.query(runs.partition(r.route), ""))
        assert not any(
            s in repr(rows) for s in ["Do not store search reply", "Official fact.", "not evidence"]
        )
    # Only discovery metadata can be reused. Evidence has a separate interval.
    again = journal.prepare([APPROVAL], load_papers=papers)
    assert again.events == (paper,)
    assert runs.get.call_count == 4 and runs.search.send.call_count == 2
    runs.clock.advance(30)
    assert journal.resolve_evidence(APPROVAL, expected_version=release.lead.version) == release
    runs.clock.advance(30)
    runs.get.side_effect = None
    runs.get.return_value = XML.replace(b"Official", b"Changed")
    with pytest.raises(ValueError):
        journal.resolve_evidence(APPROVAL, expected_version=release.lead.version)


def test_hints_not_proof(journal):
    batch = journal.prepare(load_papers=papers)
    assert len(batch.held) == 3 and len(batch.events) == 1 and journal.runs.get.call_count == 3
    assert set(batch.held.values()) == {"EVIDENCE_REQUIRED"}


def test_block_related_and_ambiguous(journal):
    other = replace(APPROVAL, related_ids=(source_event(PAPER),))
    store = journal.runs.store
    row = store.get("SETUP", "READY")
    row["primary_approvals"].append(other.fingerprint)
    store.commit(row)
    batch = journal.prepare([APPROVAL, other], load_papers=papers)
    assert len(batch.events) == 1
    journal.permit.excluded = frozenset([source_event(PAPER)])
    batch = journal.prepare([other], load_papers=papers)
    assert not batch.events and journal.runs.get.call_count == 3


@pytest.mark.parametrize("purpose", ["early", "rehearsal", "candidate", "comparison"])
def test_no_permission(journal, purpose):
    journal.permit.purpose = purpose
    with pytest.raises(Hold):
        journal.prepare(load_papers=papers)
    assert not journal.runs.get.called and not journal.runs.search.send.called


def test_no_default_or_expired_access(journal):
    runs = journal.runs
    journal.policies = ()
    assert len(journal.prepare(load_papers=papers).results) == 1
    assert not runs.get.called and not runs.search.send.called
    for p in (
        replace(POLICIES[0], until=millis(NOW)),
        replace(POLICIES[0], policy_id="unregistered"),
    ):
        with pytest.raises(Hold):
            runs.discover(p, "releases")
    runs.discover(POLICIES[0], "releases")
    runs.store.commit(dict(runs.store.get("SETUP", "READY"), revoked=True))
    with pytest.raises(Hold):
        runs.read(POLICIES[0], "releases")
    assert runs.get.call_count == 1


def test_curve_correction_and_regression(journal):
    runs = journal.runs

    def fetch(document):
        runs.get.side_effect = None
        runs.get.return_value = encoded(document)
        r = runs.discover(POLICIES[0], "releases")
        runs.clock.advance(86400)
        runs.day += timedelta(days=1)
        return r

    assert fetch(DATA).new == 1
    assert fetch(DATA).new == 0
    assert fetch(dict(DATA, releases=[dict(RELEASE, model="Rain 1.1")])).corrected == 1
    assert fetch(dict(DATA, data_through="2027-02-06")).status == "INVALID_RESPONSE"
    assert runs.store.get("DISCOVERY_CURSOR", "durability#releases")["data_through"] == "2027-02-07"


def test_timeout_does_not_restart_or_block_other_routes(journal):
    journal.runs.get.side_effect = TimeoutError()
    for _ in range(2):
        batch = journal.prepare(load_papers=papers)
        assert len(batch.events) == 1 and batch.results[0].status != "DONE"
    assert journal.runs.get.call_count == 3 and journal.runs.search.send.call_count == 2


def test_priority_keeps_relevance_and_deadline_first(journal):
    event = journal.prepare(load_papers=papers).events[0]
    multi = Selection(event, 1, (), "K01", "更新", "中", "Example", 0, None, None, None)
    single = replace(multi, event=replace(event, routes=("arxiv",)))
    assert priority(multi, NOW) < priority(single, NOW)
    assert priority(replace(single, strength="強"), NOW) < priority(multi, NOW)
    assert priority(replace(single, deadline=millis(NOW) + 60000), NOW) < priority(multi, NOW)


def test_same_feed_two_products_one_fetch(journal):
    second = URL + "-pro"
    item = (
        XML[XML.index(b"<item>") : XML.index(b"</channel>")]
        .replace(URL.encode(), second.encode())
        .replace(b"Rain", b"Wind")
    )
    xml = XML.replace(b"</channel>", item + b"</channel>")
    data = dict(
        DATA, releases=[RELEASE, dict(RELEASE, id="lab-wind", model="Wind 1.0", source=second)]
    )
    hits = durability(data)[1]
    a = Approval(PRIMARY, (reference(hits[0]),))
    b = Approval(
        replace(
            PRIMARY, announcement=replace(PRIMARY.announcement, product="Wind", official=second)
        ),
        (reference(hits[1]),),
    )
    store = journal.runs.store
    store.commit(
        dict(store.get("SETUP", "READY"), primary_approvals=[a.fingerprint, b.fingerprint])
    )
    journal.policies = POLICIES[:1]
    journal.runs.get.side_effect = [encoded(data), xml]
    batch = journal.prepare([a, b], load_papers=papers)
    assert {e.lead.url for e in batch.events} == {PAPER, URL, second}
    assert journal.runs.get.call_count == 2
    retry = journal.prepare([a, b], load_papers=papers)
    assert retry.results[0].new == 0 and set(retry.held.values()) == {"INTERVAL"}
    assert journal.runs.get.call_count == 2


def test_bad_paper_and_bad_citation_do_not_remove_other_candidates(journal):
    def load(*args, **kwargs):
        events = papers(*args, **kwargs)
        paper = events[0]
        events.append(replace(paper, stories=(replace(paper.lead, description_hash="invalid"),)))
        return events

    data = reply()
    annotations = data["output"][1]["content"][0]["annotations"]
    annotations.insert(0, dict(annotations[0], url="http://example.org/"))
    journal.runs.search.send.return_value = WireReply(200, data)
    batch = journal.prepare([APPROVAL], load_papers=load)
    assert len(batch.events) == 2 and batch.paper_holds == 1 and not batch.held


@pytest.mark.parametrize(("code", "retry"), [(403, None), (429, "86400")])
def test_hub_failure_stops_both_lists(journal, code, retry):
    from pjt03.discovery.primary import Refused

    journal.runs.get.side_effect = Refused(code, retry)
    journal.policies = (POLICIES[1],)
    batch = journal.prepare(load_papers=papers)
    assert batch.results[1].reason == "ROUTE_BLOCKED"
    assert journal.runs.get.call_count == 1 and len(batch.events) == 1


def test_release_metadata_without_source_or_day():
    _, (hit,) = durability(dict(DATA, releases=[dict(RELEASE, source="", sourcing="", day="")]))
    assert (hit.url, hit.kind, hit.day) == (None, "unknown", None)
    link = citations(reply())[0]
    assert link.version == replace(link, title="別の言語の見出し").version


def test_editing_only_sees_bound_release(journal):
    paper, release = journal.prepare([APPROVAL], load_papers=papers).events
    prompt, data = journal.editorial_inputs(release, "select", approval=APPROVAL)
    article, _ = journal.editorial_inputs(release, "article", approval=APPROVAL)
    assert "対象製品" in article and "要旨" not in article
    assert "単独の発表" in prompt and "新着研究論文" not in prompt
    assert b"Official fact." in data and b"not evidence" not in data and b"Cited" not in data
    assert "新着研究論文" in journal.editorial_inputs(paper, "select")[0]
    for story in (
        replace(release.lead, title="New title"),
        replace(release.lead, facts=("Injected",)),
    ):
        with pytest.raises(Hold):
            journal.editorial_inputs(
                replace(release, stories=(story,)), "select", approval=APPROVAL
            )
    with pytest.raises(Hold):
        journal.editorial_inputs(release, "select")
    store = journal.runs.store
    store.commit(dict(store.get("SETUP", "READY"), primary_approvals=[]))
    with pytest.raises(Hold):
        journal.editorial_inputs(release, "select", approval=APPROVAL)


def test_primary_refusal_is_visible_and_blocks_reread(journal):
    from pjt03.discovery.primary import Refused

    journal.policies = POLICIES[:1]
    approval = replace(APPROVAL, refs=APPROVAL.refs[:1])
    store = journal.runs.store
    store.commit(dict(store.get("SETUP", "READY"), primary_approvals=[approval.fingerprint]))
    journal.runs.get.side_effect = [encoded(DATA), Refused(403, None)]
    batch = journal.prepare([approval], load_papers=papers)
    assert set(batch.held.values()) == {"FETCH_REFUSED"}
    journal.runs.clock.advance(60)
    assert set(journal.prepare([approval], load_papers=papers).held.values()) == {"ROUTE_BLOCKED"}
    assert journal.runs.get.call_count == 2


def test_revoke_in_paper_collection_aborts_whole_pass(journal):
    def revoked(*args, **kwargs):
        raise Hold("PERMISSION_CHANGED")

    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        journal.prepare([APPROVAL], load_papers=revoked)
    assert journal.runs.get.call_count == 3


@pytest.fixture
def early_journal(journal):
    runs = journal.runs
    runs.store = Store(runs.store.client, OperationsLedger("early"))
    runs.day = date(2026, 12, 17)
    runs.clock = FixtureClock(datetime(2026, 12, 16, 16, 0, tzinfo=JST))
    until = millis(datetime(2026, 12, 28, tzinfo=JST))
    journal.permit.purpose = "early"
    journal.permit.until = until
    journal.policies = tuple(replace(p, until=until) for p in journal.policies)
    runs.search = replace(
        runs.search,
        store=runs.store,
        clock=runs.clock,
        day=runs.day,
        limit_micro_usd=4_000_000,
        policy=replace(runs.search.policy, until=until),
    )
    runs.store.commit(
        dict(
            pk="SETUP",
            sk="READY",
            purpose="early",
            grant="g",
            until=until,
            limit=4_000_000,
            discovery_plan=dict(
                metadata=True,
                routes=[p.route for p in journal.policies],
                until=until,
                policy_id="policy-v1",
                min_interval_s=10,
                search_bounds_verified=True,
            ),
            discovery={p.route: p.fingerprint for p in journal.policies},
            web_search=runs.search.policy.fingerprint,
        )
    )
    return journal


def test_early_opt_in_keeps_paper_scope_and_shares_provider_budget(early_journal):
    journal = early_journal
    runs = journal.runs
    original = papers(purpose="daily")[0]
    wrong_source = replace(
        original, stories=(replace(original.lead, published_at=millis(runs.clock.now())),)
    )
    load = Mock(return_value=Harvest([wrong_source], 0))
    batch = journal.prepare(load_papers=load)
    assert load.call_args.kwargs["purpose"] == "early"
    assert not batch.events and batch.paper_holds == 1
    assert runs.search.send.call_count == 2
    total = runs.store.get("PROBE_DAY#2026-12-16", "TOTAL")
    assert total["providers"]["openai"]["spent"] == total["spent_micro_usd"] == 20040
    assert total["limit_micro_usd"] == 4_000_000


@pytest.mark.parametrize("field", ["purpose", "plan", "expired", "route", "table"])
def test_early_gate_before_io(early_journal, field):
    runs = early_journal.runs
    setup = runs.store.get("SETUP", "READY")
    if field == "purpose":
        setup["purpose"] = "daily"
    elif field == "plan":
        del setup["discovery_plan"]
    elif field == "expired":
        setup["discovery_plan"]["until"] = millis(runs.clock.now())
    elif field == "route":
        setup["discovery_plan"]["routes"] = ["hf_hub"]
    runs.store.commit(setup)
    if field == "table":
        runs.store.table += "-other"
    with pytest.raises(Hold):
        runs.discover(early_journal.policies[0], "releases")
    with pytest.raises(Hold):
        runs.search("ja")
    runs.get.assert_not_called()
    runs.search.key.assert_not_called()


def test_early_ledger_keeps_separate_openai_cap(early_journal):
    runs = early_journal.runs
    runs.store.commit(
        dict(
            pk="PROBE_DAY#2026-12-16",
            sk="TOTAL",
            spent_micro_usd=2_990_000,
            reserved_micro_usd=0,
            limit_micro_usd=4_000_000,
            providers={"openai": dict(spent=2_990_000, reserved=0)},
        )
    )
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        runs.search("ja")
    runs.search.key.assert_not_called()


def test_early_discovery_issue_window(early_journal):
    runs = early_journal.runs
    for day, hour, minute, issue, allowed in (
        (15, 18, 0, 16, False),
        (16, 15, 59, 17, False),
        (16, 16, 0, 17, True),
        (17, 6, 44, 18, False),
        (17, 6, 45, 17, False),
        (26, 16, 0, 27, True),
        (27, 6, 44, 27, True),
        (27, 6, 45, 27, False),
        (27, 16, 0, 28, True),
    ):
        runs.clock = FixtureClock(datetime(2026, 12, day, hour, minute, tzinfo=JST))
        runs.day = date(2026, 12, issue)
        search = replace(runs.search, clock=runs.clock, day=runs.day)
        for check in (runs.check, search._check):
            if allowed:
                check()
            else:
                with pytest.raises(Hold, match="WINDOW_CLOSED"):
                    check()


def test_pass_cache_shares_rss_without_bypassing_revocation(journal):
    journal.prepare(load_papers=papers)
    cache = {}
    first = journal.resolve_evidence(APPROVAL, cache=cache)
    assert journal.resolve_evidence(APPROVAL, cache=cache) == first
    assert journal.runs.get.call_count == 4
    store = journal.runs.store
    store.commit(dict(store.get("SETUP", "READY"), primary_approvals=[]))
    with pytest.raises(Hold, match="PERMISSION_DENIED"):
        journal.resolve_evidence(APPROVAL, cache=cache)
    assert journal.runs.get.call_count == 4


def test_recovered_citations_survive_reload_without_charging_or_promoting(journal):
    from pjt03.daily.route_outcomes import _summary
    from pjt03.discovery.board import project

    runs = journal.runs
    body = reply()
    body["output"][-1]["status"] = "completed"
    body["output"].insert(
        1,
        dict(
            type="web_search_call",
            status="failed",
            action={"type": "open_page", "url": "https://private.example/page"},
        ),
    )
    runs.search.send.return_value = WireReply(200, body)
    for _ in range(2):
        batch = journal.prepare(load_papers=papers)
        report = project(batch, DAY, ["web_search"])
        result = next(r for r in report["routes"] if r["id"] == "web_search")
        assert _summary(result) == dict(status="PARTIAL", count=2, reason="CALL_INCOMPLETE")
        assert any(
            i["url"] == URL and not i["verified"] and i["routes"] == ["web_search"]
            for i in report["items"]
        )
        assert "Do not store" not in repr(report)
    assert runs.search.send.call_count == 2
    total = runs.store.get("PROBE_DAY#2027-02-07", "TOTAL")
    assert total["reserved_micro_usd"] == 510192 and total["spent_micro_usd"] == 0


def test_owner_release_selection_byte_boundary(journal):
    from pjt03.adapters.models import response_format
    from pjt03.common.config import encoded
    from pjt03.daily.calls import daily_limits
    from pjt03.editorial.paper_pilot import inputs
    from pjt03.run_control.costs import ROUTES

    _, release = journal.prepare([APPROVAL], load_papers=papers).events
    day = date(2026, 12, 23)

    def build(n, early=True, edition=day):
        return inputs(
            release, "select", daily=True, early=early, edition=edition, lectures=["講義" + "x" * n]
        )

    prompt, data = build(0)
    overhead = (
        len(prompt.encode()) + len(data) + len(encoded(response_format(ROUTES["select"]))) + 512
    )
    padding = 12288 - overhead
    assert padding > 2048
    assert b"x" * padding in build(padding)[1]
    with pytest.raises(Hold, match="INPUT_TOO_LARGE"):
        build(padding + 1)
    for owner, edition in [(True, date(2026, 12, 22)), (False, day), (True, None)]:
        build(padding - 2048, owner, edition)
        with pytest.raises(Hold, match="INPUT_TOO_LARGE"):
            build(padding - 2047, owner, edition)
    assert daily_limits(OperationsLedger("daily"), day)["select"] == (10240, 1536)
    assert daily_limits(OperationsLedger("early"), day)["select"] == (12288, 4096)


@pytest.mark.parametrize("secondary", [False, True])
def test_daily_product_selection_prompt_is_pinned_to_owner_edition(secondary):
    from pjt03.editorial.paper_pilot import instruction
    from pjt03.editorial.selection import ROOT

    def prompt(day, *, early=True, stage="select", release=True, daily=True):
        return instruction(
            stage, daily=daily, release=release, edition=day, secondary=secondary, early=early
        )

    before, after = date(2026, 12, 23), date(2026, 12, 24)
    v1 = (ROOT / "prompts/release-select.txt").read_text()
    v2 = (ROOT / "prompts/release-select-v2.txt").read_text()
    assert v1 in prompt(before) and v2 not in prompt(before)
    assert prompt(after) == prompt(before).replace(v1, v2)
    assert "AIでの用途を仮定" in prompt(after)
    assert prompt(after, early=False) == prompt(before)
    assert v2 not in prompt(None)
    assert prompt(after, release=False) == prompt(before, release=False)
    assert prompt(after, daily=False) == prompt(before, daily=False)
    for stage in ("article", "question"):
        assert prompt(after, stage=stage) == prompt(before, stage=stage)
    assert v2 not in prompt(after, stage="check")
    assert prompt(after, stage="check", early=False) == prompt(before, stage="check")


def test_owner_selection_changes_only_product_prompt_and_keeps_all_evidence(journal):
    from pjt03.editorial.paper_pilot import inputs
    from pjt03.editorial.selection import ROOT

    paper, release = journal.prepare([APPROVAL], load_papers=papers).events

    def build(event, day, *, owner=True):
        return inputs(event, "select", daily=True, early=owner, edition=date(2026, 12, day))

    old, original = build(release, 23)
    new, payload = build(release, 24)
    assert (old, original) == build(release, 24, owner=False)
    assert (new, payload) == build(release, 27)
    assert payload == original and b"Official fact." in payload
    assert (ROOT / "prompts/release-select-v2.txt").read_text() in new
    assert build(paper, 23) == build(paper, 24)


def test_reserve_endpoint_respects_both_short_and_long_intervals(journal):
    clock = journal.runs.clock
    assert journal.reserve_endpoint(FEED, 300)
    cursor = journal._cursor(FEED)
    assert cursor["next_at"] - cursor["at"] == 300 * 1000
    clock.advance(299)
    assert not journal.reserve_endpoint(FEED, 300)
    clock.advance(1)
    assert not journal.reserve_endpoint(FEED, 3600)
    assert journal.reserve_endpoint(FEED, 300)
    clock.advance(3600)
    assert journal.reserve_endpoint(FEED, 3600)
    clock.advance(300)
    assert not journal.reserve_endpoint(FEED, 300)
