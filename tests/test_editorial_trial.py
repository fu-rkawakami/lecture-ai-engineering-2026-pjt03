"""In-memory owner run. Never open provider connections or use private inputs."""

import json
from dataclasses import asdict
from datetime import date, timedelta

import pytest
from manual_case import begin, current, inputs
from test_daily_harvest import issue
from test_early_harvest import ir
from test_early_operations import isolated as isolated
from test_operations import env as env

from pjt03.adapters.models import WireReply, _send_http
from pjt03.daily import early
from pjt03.daily.desk import minute
from pjt03.discovery.search import search_body
from pjt03.editorial.selection import ROOT, Hold
from pjt03.operations import manual, shared_io, shared_run
from pjt03.run_control.costs import HELIUM, LUNA, SOL, Budget, Usage, editorial_route

START = date(2026, 12, 18)


@pytest.fixture
def session(isolated, monkeypatch):
    _, clock = isolated
    clock.advance(8 * 86400)
    shared_run.move(begin(isolated, monkeypatch, day=START), minute(START, 18, 3))
    run = current(isolated)
    store, sim, _ = shared_run.session(run)
    return run, store, sim


@pytest.mark.parametrize("edition", ["legacy", "six"])
def test_owner_wire_and_ledger(session, monkeypatch, edition):
    monkeypatch.setattr("pjt03.daily.policy.NEW_ARTICLE_FORMAT", edition)
    run, store, sim = session
    sample = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_text())[0]
    at = sim.now()
    item = ir(at=at, title=sample["title"], abstract=" ".join(sample["facts"]))
    sent = []
    expected = [
        ("select", LUNA, "selection"),
        ("article", SOL, "json_object"),
        ("check", LUNA, "verification"),
        ("question", SOL, "json_object"),
    ]

    if edition == "six":
        from test_editorial import unanimous
        from test_six_articles import SIX

        expected.pop()
        for key in ("topic", "nearest_topic", "related"):
            del sample["responses"]["select"][key]
        sample["responses"].update(
            article=SIX, check=unanimous(dict(SIX, article_format="six"), [0, 1, 2])
        )

    def send(route, payload):
        body = json.loads(payload)
        fmt = body["text"]["format"]
        stage, _, _ = expected[len(sent)]
        sent.append((route, body["model"], body["reasoning"], fmt.get("name", fmt["type"])))
        reply = sample["responses"][stage]
        if stage == "select":
            assert set(fmt["schema"]["required"]) == reply.keys()
        if stage == "check":
            reply = dict(reply, reference=json.loads(body["input"][1]["content"])["reference"])
        return WireReply(
            200,
            dict(
                status="completed",
                model=route.model,
                output=[
                    dict(
                        type="message",
                        role="assistant",
                        content=[
                            dict(type="output_text", text=json.dumps(reply, ensure_ascii=False))
                        ],
                    )
                ],
                usage=dict(
                    input_tokens=300,
                    output_tokens=155,
                    input_tokens_details=dict(cached_tokens=0),
                    output_tokens_details=dict(reasoning_tokens=5),
                ),
            ),
        )

    batch = inputs(run, feeds={early.URL: issue(item, at=at)}, send=send)
    assert shared_run.execute(run, inputs=batch)["state"] in ("DONE", "PARTIAL")
    assert shared_run.execute(run, inputs=batch)["state"] == "DUPLICATE"
    assert sent == [(r, r.model, {"effort": "high"}, fmt) for _, r, fmt in expected]
    (draft,) = store.query("NEWS", "")
    assert draft["state"] == "READY" and draft["judge_profile"].startswith(LUNA.model)
    attempts = list(store.query("PROBE#" + draft["due"], "TRY#"))
    assert len(attempts) == len(expected)
    for stage, route, _ in expected:
        (row,) = [a for a in attempts if a["stage"] == stage]
        assert row["route"] == asdict(route)
        assert row["actual_micro_usd"] == route.micros(300, 155)
    with shared_io.isolated(store, sim, batch):
        with pytest.raises(Hold, match="ROUTE_DENIED"):
            _send_http(HELIUM, {}, b"{}", None)
    assert not list(manual.plain(run.base).query("NEWS", ""))
    assert editorial_route("article") == HELIUM and editorial_route("check") == SOL


def test_trial_scope_and_settlement(session):
    run, store, sim = session
    day = START + timedelta(days=1)
    budget = Budget(store, 3_500_000, 8192, 16384)

    def reserve(route):
        return budget.reserve(
            day,
            sim.now(),
            "a" * 64,
            "article",
            "b" * 64,
            route=route,
            simulated=False,
            budget_purpose="manual",
            repair_phase="initial",
        )

    with shared_io.isolated(store, sim, inputs(store.run)):
        assert editorial_route("article", repair_phase="repair") == LUNA
        assert editorial_route("article", correction_version=1) == LUNA
        assert editorial_route("article", rewrite_version=1) == LUNA
        assert editorial_route("check", repair_phase="repair") == LUNA
        assert editorial_route("question", rewrite_version=1) == SOL
        assert search_body("test")["model"] == LUNA.model
        for wrong in (HELIUM, LUNA, None):
            with pytest.raises(Hold, match="ROUTE_DENIED"):
                reserve(wrong)
        ticket = reserve(SOL)
        assert store.get(ticket.pk, ticket.sk)["reserved_micro_usd"] == 180224
        with pytest.raises(Hold, match="OUTCOME_UNKNOWN"):
            reserve(SOL)
    with pytest.raises(Hold, match="ROUTE_DENIED"):
        reserve(SOL)
    assert budget.settle(ticket, sim.now(), "DONE", usage=Usage(300, 150, 5, 0, 0)) == SOL.micros(
        300, 155
    )
    with shared_io.isolated(store, sim, inputs(store.run)):
        with pytest.raises(Hold, match="ALREADY_SETTLED"):
            reserve(SOL)


def test_rewrite_settles_at_luna_rate_after_leaving_trial(session):
    _, store, sim = session
    day = START + timedelta(days=1)
    budget = Budget(store, 3_500_000, 16384, 16384)
    event = "c" * 64
    store.commit(
        dict(
            pk="NEWS", sk=event, state="REWRITE", rewrite_version=1, rewrite_used=True, due=str(day)
        )
    )
    with shared_io.isolated(store, sim, inputs(store.run)):
        ticket = budget.reserve(
            day,
            sim.now(),
            event,
            "article",
            "d" * 64,
            simulated=False,
            budget_purpose="manual",
            route=LUNA,
            rewrite_version=1,
        )
    row = store.get(ticket.pk, ticket.sk)
    assert row["rewrite_version"] == 1
    assert row["reserved_micro_usd"] == LUNA.micros(16384, 16384)
    assert budget.settle(ticket, sim.now(), "DONE", usage=Usage(300, 150, 5, 0, 0)) == LUNA.micros(
        300, 155
    )
    total = store.get("PROBE_DAY#" + str(store.run.clock.now().date()), "TOTAL")
    assert total["providers"] == {"openai": dict(reserved=0, spent=LUNA.micros(300, 155))}


def test_trial_never_borrows_from_google_or_scheduled_allowance(session):
    _, store, sim = session
    budget = Budget(store, 3_500_000, 8192, 16384)

    def reserve(key):
        return budget.reserve(
            START + timedelta(days=1),
            sim.now(),
            key * 64,
            "article",
            key * 64,
            route=SOL,
            simulated=False,
            budget_purpose="manual",
            repair_phase="initial",
        )

    with shared_io.isolated(store, sim, inputs(store.run)):
        # The total still has room, but OpenAI's own share of the day does not.
        spent = {"openai": dict(reserved=0, spent=3_000_000 - 2 * 180224)}
        store.commit(
            dict(
                pk="PROBE_DAY#" + str(store.run.clock.now().date()),
                sk="TOTAL",
                limit_micro_usd=3_500_000,
                spent_micro_usd=spent["openai"]["spent"],
                reserved_micro_usd=0,
                providers=spent,
                allocation=dict(development=spent),
            )
        )
        for key in "ab":
            reserve(key)
        with pytest.raises(Hold, match="BUDGET_BLOCKED"):
            reserve("c")
    total = store.get("PROBE_DAY#" + str(store.run.clock.now().date()), "TOTAL")
    assert total["providers"] == {"openai": dict(reserved=2 * 180224, spent=3_000_000 - 2 * 180224)}
