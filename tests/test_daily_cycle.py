"""End-to-end operational cycle using fictional external responses only."""

import json
from datetime import datetime, timedelta

import pytest
from judge_reply import untagged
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
from pjt03.editorial.paper_pilot import DAILY_LIMITS, TERMS
from pjt03.editorial.selection import ROOT
from pjt03.run_control.costs import ROUTES, Usage

EVENING = datetime(2027, 2, 7, 18, tzinfo=JST)
MORNING = datetime(2027, 2, 8, 7, tzinfo=JST)


@pytest.mark.parametrize("purpose", ["daily", "rehearsal"])
def test_evening_to_morning_with_manual_approval(tmp_path, monkeypatch, purpose, local_reader):
    from pjt03.daily.scope import exclusions, setup

    # This cycle replays an old quiz, including quiz-only edits and delayed approval.
    monkeypatch.setattr("pjt03.daily.policy.NEW_ARTICLE_FORMAT", "legacy")

    records = {
        k: [{"canonical_url": f"https://arxiv.org/abs/2612.{i:05d}"}]
        for i, k in enumerate(["development", "comparison", "evaluation"], 1)
    }
    if purpose == "daily":
        records["rehearsal"] = []
    shift = timedelta(days=5 if purpose == "rehearsal" else 0)
    evening, morning = EVENING - shift, MORNING - shift
    sample = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_text())[0]
    permission = tmp_path / "fictional.json"
    permission.write_text(
        json.dumps(
            dict(
                policy_id="fictional-cycle",
                purpose=purpose,
                source="arxiv_cs_cl",
                basis=TERMS,
                expires_at=(
                    EVENING if purpose == "rehearsal" else MORNING + timedelta(days=16)
                ).isoformat(),
                fetch=True,
                metadata=True,
                excluded_event_ids=exclusions(records, purpose)["excluded_event_ids"],
                retain_abstract=True,
                openai_paid=True,
                google_paid=True,
                local_web=True,
                limit_micro_usd=1_000_000,
            )
        )
    )
    permit = read_permit(permission, purpose)
    calls = []
    abstract = " ".join(sample["facts"])

    def feed(self, source, headers):
        assert source.feed_url == "https://rss.arxiv.org/rss/cs.CL"
        calls.append("feed")
        return issue(item(evening, title=sample["title"], abstract=abstract), at=evening)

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
        assert source["title"] == sample["title"] and source["version"] == PAPER + "v1"
        assert untagged(payload)["facts"] == abstract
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
        store = Store(fixture_client(), DailyLedger(purpose))
        create_fixture_table(store.client, store.table)
        store.commit(setup(permit, records, evening))
        clock = FixtureClock(evening)
        desk = Desk(store, clock, permit)
        paths = local_reader(desk)
        if purpose == "daily":
            from pjt03.daily.calls import Pause

            enqueue = Desk.enqueue

            def save_then_pause(*args, **kwargs):
                assert enqueue(*args, **kwargs)
                raise Pause("TIME_SLICE")

            with monkeypatch.context() as m:
                m.setattr(Desk, "enqueue", save_then_pause)
                tick(store, clock, permit)
            interrupted = store.get("NIGHT", morning.date().isoformat())
            assert interrupted["state"] == "WAITING" and "pipeline" not in interrupted
            clock.advance(900)
        tick(store, clock, permit)
        expected = ["feed", "select", "article", "check", "question"]
        assert calls == expected
        stage_counts = store.get("NIGHT", morning.date().isoformat())["pipeline"]
        assert stage_counts["passed"] == 1 and sum(stage_counts.values()) == 1
        total = store.get("PROBE_DAY#" + evening.date().isoformat(), "TOTAL")
        assert total["reserved_micro_usd"] == 0
        assert total["spent_micro_usd"] == sum(
            ROUTES[stage].micros(300, 155) for stage in expected[1:]
        )
        (candidate,) = desk.admin()
        assert candidate["state"] == "READY"
        if purpose == "rehearsal":
            from pjt03.daily.revision import FIELDS, QUIZ, edit
            from pjt03.editorial.selection import Hold

            ident = candidate["id"]
            desk.decide(
                ident,
                candidate["version"],
                "approve_both",
                "初稿確認",
                confirmed=True,
                confirmed_article_format="legacy",
            )
            q = {k: candidate["question"][k] for k in QUIZ}
            q["rationale"] += "比較条件に注意。"
            edit(desk, ident, desk.admin()[0]["version"], "question", q, "理由を追記")
            changed = desk.admin()[0]
            assert changed["state"] == "APPROVED" and not changed["with_question"]
            values = {k: candidate[k] for k in FIELDS}
            values["title"] = values["title"].replace("検索", "探索")
            assert candidate["title"] != values["title"]
            edit(desk, ident, changed["version"], "article", values, "見出し修正")
            pending = desk.admin()[0]
            assert pending["state"] == "RECHECK" and not pending["claims"]
            with pytest.raises(Hold):
                desk.decide(
                    ident,
                    pending["version"],
                    "approve",
                    "不可",
                    confirmed=True,
                    confirmed_article_format="legacy",
                )
            clock.advance(900)
            with monkeypatch.context() as m:
                from pjt03.daily.calls import Calls, Pause

                def wait(*args, **kwargs):
                    raise Pause("RETRY_BLOCKED")

                m.setattr(Calls, "__call__", wait)
                tick(store, clock, permit)
                paused = store.get("NEWS", ident)
                assert paused["retry_at"] and paused["review_version"] == pending["version"]
                tick(store, clock, permit)
                assert store.get("NEWS", ident) == paused
            clock.advance(900)
            assert tick(store, clock, permit)["state"] == "READY"
            candidate = desk.admin()[0]
            assert candidate["reference"] and candidate["title"] == values["title"]
            expected.append("check")
            total = store.get("PROBE_DAY#" + evening.date().isoformat(), "TOTAL")
        assert desk.listing()[0] == []
        clock.advance(15 * 60)
        tick(store, clock, permit)
        assert calls == expected
        desk.decide(
            candidate["id"],
            candidate["version"],
            "approve",
            "出典を確認",
            confirmed=True,
            confirmed_article_format="legacy",
        )
        desk.decide(candidate["id"], desk.admin()[0]["version"], "approve_question", "設問を確認")
        assert desk.listing()[0] == []
        clock.at = morning
        assert tick(store, clock, permit)["state"] == "PUBLISHED"
        key = morning.date().isoformat()
        expected_paths = ["/", f"/?since={key}&through={key}", "/news/" + candidate["id"]]
        assert paths == expected_paths
        selected, status = desk.listing(
            q="正答率", lecture_no="4", since=morning.date().isoformat()
        )
        (article,) = selected
        assert article["id"] == candidate["id"] and article["state"] == "PUBLISHED"
        assert article["title"] == candidate["title"]
        assert article["question"] and "facts" not in article and "original_title" not in article
        assert desk.detail(article["id"]) == article
        assert not desk.listing(q="該当なし")[0]
        clock.advance(5 * 60)
        tick(store, clock, permit)
        assert desk.listing() == ([article], status)
        assert paths == expected_paths
        assert calls == expected
        assert store.get("PROBE_DAY#" + evening.date().isoformat(), "TOTAL") == total
        assert not store.get("PROBE_DAY#" + morning.date().isoformat(), "TOTAL")

        clock.advance(10 * 60)
        assert tick(store, clock, permit)["state"] == "OK"
        assert paths == expected_paths * 2
        assert not list(store.query("CACHE", ""))
        assert not desk.admin()[0]["facts"]
        assert desk.detail(article["id"])["title"] == article["title"]
        assert "why" not in desk.detail(article["id"])
        desk.answer(article["id"], article["version"], 0, 0)
        from pjt03.daily.export import operations_input
        from pjt03.daily.recovery import resolve
        from pjt03.editorial.selection import Hold
        from pjt03.evaluation.metrics import operations

        if purpose == "daily":
            data = operations_input(store, permit, clock.now())["operations"]
            day = morning.date().isoformat()
            assert data["days"][day]["candidates"] == 1
            assert len(data["charges"]) == 4 and all(
                r["delivery_day"] == day for r in data["charges"]
            )
            metrics = operations(data)
            assert metrics["delivered"]["n"] == 1
            assert metrics["costs"]["actual_micro_usd"] == total["spent_micro_usd"]
            assert metrics["costs"]["target"] is None
        else:
            with pytest.raises(Hold):
                operations_input(store, permit, clock.now())
            from pjt03.daily.export import rehearsal_input

            assert rehearsal_input(store, permit, clock.now()) == dict(
                rehearsal=[{"canonical_url": "https://arxiv.org/abs/" + PAPER}]
            )
        permission.write_text("{}")
        resolve(
            store,
            clock.now(),
            dict(
                action="hide",
                id=article["id"],
                revision=desk.store.get("NEWS", article["id"])["revision"],
                evidence="e" * 64,
            ),
        )
        assert store.get("NEWS", article["id"])["state"] == "HIDDEN"
        assert calls == expected
