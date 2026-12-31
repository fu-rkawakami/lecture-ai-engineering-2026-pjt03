"""End-to-end operational cycle using fictional external responses only."""

import json
from datetime import datetime, timedelta

import pytest
from judge_reply import untagged
from moto import mock_aws
from test_daily_harvest import issue, item

from pjt03.adapters import models
from pjt03.adapters.dynamo import Store, create_fixture_table
from pjt03.adapters.dynamo import test_client as fixture_client
from pjt03.adapters.feed_http import HttpsFeed
from pjt03.common.clock import JST, FixtureClock
from pjt03.common.config import DailyLedger
from pjt03.daily.desk import Desk
from pjt03.daily.jobs import tick
from pjt03.daily.policy import read_permit
from pjt03.editorial.paper_pilot import DAILY_LIMITS, TERMS
from pjt03.editorial.selection import ROOT
from pjt03.run_control.costs import ROUTES, Usage

EVENING = datetime(2027, 2, 7, 18, tzinfo=JST)
MORNING = datetime(2027, 2, 8, 7, tzinfo=JST)


@pytest.mark.parametrize("edition", ["six", "legacy"])
def test_149_synthetic_issues(tmp_path, monkeypatch, local_reader, edition):
    monkeypatch.setattr("pjt03.daily.policy.NEW_ARTICLE_FORMAT", edition)
    sample = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_text())[0]
    if edition == "six":
        from test_editorial import unanimous
        from test_six_articles import SIX

        for key in ("topic", "nearest_topic", "related"):
            del sample["responses"]["select"][key]
        sample["responses"].update(
            article=SIX, check=unanimous(dict(SIX, article_format="six"), [0, 1, 2])
        )
    permission = tmp_path / "fictional.json"
    permission.write_text(
        json.dumps(
            dict(
                policy_id="fictional-cycle",
                purpose="daily",
                source="arxiv_cs_cl",
                basis=TERMS,
                expires_at=(MORNING + timedelta(days=1)).isoformat(),
                fetch=True,
                metadata=True,
                excluded_event_ids=[],
                retain_abstract=True,
                openai_paid=True,
                google_paid=True,
                local_web=True,
                limit_micro_usd=1_000_000,
            )
        )
    )
    permit = read_permit(permission, "daily")
    calls = []
    abstract = " ".join(sample["facts"])

    def feed(self, source, headers):
        assert source.feed_url == "https://rss.arxiv.org/rss/cs.CL"
        calls.append("feed")
        return issue(
            *(
                item(EVENING, paper=f"2702.{n:05d}", title=sample["title"], abstract=abstract)
                for n in range(1, 150)
            ),
            at=EVENING,
        )

    def send(route, instruction, data, max_outputs, *, api_key, legacy_selection=False):
        payload = json.loads(data)
        if route == ROUTES["select"]:
            stage = "select"
        elif route == ROUTES["check"]:
            stage = "check"
        else:
            stage = "article" if "selection" in payload else "question"
        assert route == ROUTES[stage] and max_outputs == DAILY_LIMITS[stage][1]
        assert instruction and api_key == "fake-" + route.provider
        source = payload["source_data"]
        assert set(source) == {"title", "facts", "version"}
        assert source["title"] == sample["title"] and source["version"].endswith("v1")
        assert untagged(payload)["facts"] == abstract
        calls.append(stage)
        clock.advance(5)
        result = sample["responses"][stage]
        if stage == "check":
            result = dict(result, reference=payload["reference"])
        return models.WireReply(200, dict(text=json.dumps(result, ensure_ascii=False)))

    monkeypatch.setenv("PJT03_OPENAI_KEY", "fake-openai")
    monkeypatch.setenv("PJT03_GEMINI_KEY", "fake-google")
    monkeypatch.setattr(HttpsFeed, "get", feed)
    monkeypatch.setattr(models, "send_once", send)
    monkeypatch.setattr(
        models, "decode_reply", lambda route, reply: (reply.body["text"], Usage(300, 150, 5, 0, 0))
    )
    monkeypatch.setattr(DailyLedger, "fetch_enabled", False)

    with mock_aws():
        store = Store(fixture_client(), DailyLedger("daily"))
        create_fixture_table(store.client, store.table)
        clock = FixtureClock(EVENING)
        desk = Desk(store, clock, permit)
        paths = local_reader(desk)
        store.commit(dict(pk="SETUP", sk="READY", purpose="daily", grant=permit.grant))
        first = tick(store, clock, permit)
        assert first["state"] == "WAITING" and first["reason"] == "TIME_SLICE"
        assert calls.count("select") == 120
        clock.at = EVENING + timedelta(minutes=15)
        second = tick(store, clock, permit)
        assert second["state"] == "DONE", second
        assert calls.count("feed") == 1 and calls.count("select") == 149
        assert calls.count("article") == calls.count("check") == 3
        assert calls.count("question") == (0 if edition == "six" else 3)
        assert len(desk.admin()) == 3
        for a in desk.admin():
            if edition == "six":
                desk.decide(
                    a["id"],
                    a["version"],
                    "approve",
                    "模擬承認",
                    confirmed=True,
                    confirmed_article_format="six",
                )
            else:
                desk.decide(
                    a["id"],
                    a["version"],
                    "approve_both",
                    "模擬承認",
                    confirmed=True,
                    confirmed_article_format="legacy",
                )
        clock.at = MORNING + timedelta(minutes=5)
        assert tick(store, clock, permit)["published"] == 3
        clock.advance(300)
        assert tick(store, clock, permit)["published"] == 3
        clock.advance(300)
        assert tick(store, clock, permit)["state"] == "OK"
        assert len([p for p in paths if p.startswith("/news/")]) == 6
        assert len(desk.listing()[0]) == 3
        assert not list(store.query("CACHE", ""))
        assert second["forecast_micro_usd"] == (124489 if edition == "six" else 163920)
        assert second["max_micro_usd"] == (1_102_592 if edition == "six" else 1_206_272)
