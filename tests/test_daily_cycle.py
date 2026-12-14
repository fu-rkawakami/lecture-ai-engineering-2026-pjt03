"""End-to-end operational cycle using fictional external responses only."""

import json
from datetime import datetime, timedelta

from moto import mock_aws
from test_daily_harvest import PAPER, issue, item

from pjt03.adapters import models
from pjt03.adapters.dynamo import Store, create_fixture_table
from pjt03.adapters.dynamo import test_client as fixture_client
from pjt03.adapters.feed_http import HttpsFeed
from pjt03.common.clock import JST, FixtureClock
from pjt03.common.config import DailyLedger
from pjt03.daily.desk import Desk
from pjt03.daily.jobs import tick
from pjt03.daily.policy import read_permit
from pjt03.editorial.paper_pilot import LIMITS, TERMS
from pjt03.editorial.selection import ROOT
from pjt03.run_control.costs import ROUTES, Usage

EVENING = datetime(2027, 2, 7, 18, tzinfo=JST)
MORNING = datetime(2027, 2, 8, 7, tzinfo=JST)


def test_evening_to_morning_with_manual_approval(tmp_path, monkeypatch):
    sample = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_text())[0]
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
        return issue(item(EVENING, title=sample["title"], abstract=abstract), at=EVENING)

    def send(route, instruction, data, max_outputs, *, api_key):
        payload = json.loads(data)
        if route == ROUTES["select"]:
            stage = "select"
        elif route == ROUTES["check"]:
            stage = "check"
        else:
            stage = "article" if "selection" in payload else "question"
        assert route == ROUTES[stage] and max_outputs == LIMITS[stage][1]
        assert instruction and api_key == "fake-" + route.provider
        source = payload["source_data"]
        assert set(source) == {"title", "facts", "version"}
        assert source["title"] == sample["title"] and source["version"] == PAPER + "v1"
        assert " ".join(source["facts"]) == abstract
        calls.append(stage)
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
        tick(store, clock, permit)
        expected = ["feed", "select", "article", "check", "question"]
        assert calls == expected
        total = store.get("PROBE_DAY#2027-02-07", "TOTAL")
        assert total["reserved_micro_usd"] == 0
        assert total["spent_micro_usd"] == sum(
            ROUTES[stage].micros(300, 155) for stage in expected[1:]
        )
        (candidate,) = desk.admin()
        assert candidate["state"] == "READY"
        assert desk.listing()[0] == []
        clock.advance(15 * 60)
        tick(store, clock, permit)
        assert calls == expected
        desk.decide(candidate["id"], candidate["version"], "approve_both", "出典と設問を確認")
        assert desk.listing()[0] == []
        clock.at = MORNING
        tick(store, clock, permit)
        selected, status = desk.listing(q="正答率", lecture_no="4", since="2027-02-08")
        (article,) = selected
        assert article["id"] == candidate["id"] and article["state"] == "PUBLISHED"
        assert article["title"] == sample["responses"]["article"]["title"]
        assert article["question"] and "facts" not in article and "original_title" not in article
        assert desk.detail(article["id"]) == article
        assert not desk.listing(q="該当なし")[0]
        clock.advance(5 * 60)
        tick(store, clock, permit)
        assert desk.listing() == ([article], status)
        assert calls == expected
        assert store.get("PROBE_DAY#2027-02-07", "TOTAL") == total
        assert not store.get("PROBE_DAY#2027-02-08", "TOTAL")

        clock.advance(10 * 60)
        assert tick(store, clock, permit)["state"] == "OK"
        assert not list(store.query("CACHE", ""))
        assert not desk.admin()[0]["facts"]
        assert desk.detail(article["id"])["title"] == article["title"]
        assert calls == expected
