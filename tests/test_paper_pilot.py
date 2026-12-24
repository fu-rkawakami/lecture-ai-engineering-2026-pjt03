"""A fictional set of ten papers exercises the complete one-shot AWS entry point."""

import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from pjt03.adapters import models
from pjt03.adapters.dynamo import Store
from pjt03.common.clock import JST, FixtureClock
from pjt03.common.config import ConfigError, PilotLedger, digest, encoded
from pjt03.editorial import paper_pilot as pilot
from pjt03.editorial.selection import ROOT, Hold
from pjt03.entrypoints import paper_pilot as app
from pjt03.entrypoints import paper_review
from pjt03.run_control.costs import ROUTES, Usage

AT = datetime(2026, 12, 14, 23, 59, tzinfo=JST)
SAMPLE = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_text())[0]
VALID = dict(
    title=SAMPLE["title"],
    abstract=" ".join(SAMPLE["facts"]),
    published="2020-01-01T00:00:00Z",
    updated="2026-12-13T09:00:00Z",
    category="cs.CL",
)


def manifest(rows):
    return digest(encoded(rows))


def papers():
    return [dict(VALID, id=f"2001.000{i:02d}v1") for i in range(10)]


@pytest.mark.parametrize(
    "change",
    [
        {"id": "2001.00001v2"},
        {"id": "2001.00000"},
        {"id": "other"},
        {"category": "cs.AI"},
        {"url": "https://example.invalid/"},
        {"pdf": "body"},
        {"abstract": " "},
        {"title": "x" * 513},
        {"abstract": "x" * 3201},
        {"updated": "2026-12-13T09:00:00.001Z"},
        {"updated": "2019-12-01T00:00:00Z"},
        {"published": "2026-12-12"},
        {"updated": None},
    ],
)
def test_reject_ineligible_or_injected_metadata(change):
    rows = papers()
    rows[0].update(change)
    with pytest.raises(Hold):
        pilot.load_batch(rows, manifest(rows))


def test_fixed_scope():
    rows = papers()
    assert pilot.ceiling() == 401152 < pilot.CAP
    batch = pilot.load_batch(rows, manifest(rows))
    changed = [dict(rows[0], id="2001.00000v2"), *rows[1:]]
    assert pilot.load_batch(changed, manifest(changed))[0].event_id == batch[0].event_id
    for bad in [changed, rows[:-1], list(reversed(rows)), None]:
        with pytest.raises(Hold, match="MANIFEST_MISMATCH"):
            pilot.load_batch(bad, manifest(rows))
    with pytest.raises(ConfigError):  # cannot enter fixture approval or publishing
        batch[0].lead.verify(AT)


@pytest.fixture
def env(make_run, monkeypatch):
    # Reuse the fixture's per-test table, including its Local teardown.
    # A fixed pilot table leaks the previous test's one-shot lock.
    isolated = make_run(purpose="dev").store
    client = isolated.client
    monkeypatch.setattr(PilotLedger, "table", isolated.table)
    monkeypatch.setattr(app, "FUNCTION", isolated.table)
    store = Store(client, PilotLedger())
    clock = FixtureClock(AT)
    sent = []

    def send(route, prompt, data, limit, *, api_key):
        stage = (
            "article"
            if route.provider == "google" and b'"selection"' in data
            else (
                "question"
                if route.provider == "google"
                else "select"
                if route == ROUTES["select"]
                else "check"
            )
        )
        assert route == ROUTES[stage] and limit == pilot.LIMITS[stage][1]
        assert api_key == "fake-" + route.provider and "資料" in prompt
        payload = json.loads(data)
        assert set(payload["source_data"]) == {"title", "facts", "version"}
        assert VALID["abstract"] == " ".join(payload["source_data"]["facts"])
        sent.append(stage)
        clock.advance(4)
        obj = SAMPLE["responses"][stage]
        if stage == "check":
            obj = dict(obj, reference=payload["reference"])
        return models.WireReply(200, {"text": json.dumps(obj, ensure_ascii=False)})

    monkeypatch.setattr(models, "send_once", send)
    monkeypatch.setattr(
        models, "decode_reply", lambda r, reply: (reply.body.get("text"), Usage(300, 150, 5, 0, 0))
    )
    monkeypatch.setattr(app, "Clock", lambda: clock)
    monkeypatch.setattr(
        app, "_key", lambda target: "fake-" + next(k for k, v in app.TARGETS.items() if v == target)
    )
    monkeypatch.setattr(app.boto3, "client", lambda *a, **kw: client)
    monkeypatch.setenv("PJT03_ENV", "course")
    monkeypatch.setenv("PJT03_PURPOSE", pilot.PURPOSE)
    monkeypatch.setenv("AWS_REGION", app.REGION)
    monkeypatch.setenv("PJT03_MANIFEST", manifest(papers()))
    monkeypatch.setenv("PJT03_CODE_HASH", "a" * 64)
    monkeypatch.setenv("PJT03_READ_UNTIL", (AT + timedelta(minutes=20)).isoformat())
    context = SimpleNamespace(
        function_name=app.FUNCTION, get_remaining_time_in_millis=lambda: 720000
    )

    def invoke(**extra):
        return app.handler({"papers": papers(), **extra}, context)

    return SimpleNamespace(
        store=store, clock=clock, sent=sent, invoke=invoke, context=context, send=send
    )


def test_once_across_midnight_and_no_source_in_ledger(env, capsys):
    assert pilot.LIMITS["article"] == (8192, 2048)
    assert pilot.ceiling() == 401_152
    result = env.invoke()
    assert env.sent == ["select"] * 10 + ["article", "check", "question"] * 3
    assert result["result"] == "FINISHED" and result["allocated_micro_usd"] == pilot.ceiling()
    assert result["spent_micro_usd"] == sum(c["actual_micro_usd"] for c in result["calls"])
    assert not result["pending_micro_usd"]
    assert result["elapsed_ms"] == 76000
    assert [r["status"] for r in result["rows"]] == ["DRAFT"] * 3 + ["DEFERRED"] * 7
    assert all(row["proof"]["claims"] and row["question"] for row in result["rows"][:3])
    assert env.invoke() == {"result": "ALREADY_STARTED"} and len(env.sent) == 19
    log = repr(env.store.client.scan(TableName=env.store.table)["Items"]) + repr(
        capsys.readouterr()
    )
    assert all(
        s not in log
        for s in ("Kairo", "support tickets", "fake-openai", "fake-google", "検索の正答率")
    )


def test_review_is_offline_and_bound_to_source_and_draft(env):
    result = json.loads(encoded(env.invoke()))
    page = paper_review.render(papers(), result)
    assert page.count("<article ") == page.count("<form ") == 3
    assert "fake-" not in page and "Content-Security-Policy" in page
    assert 'action="http' not in page and "Kairo" in page
    altered = papers()
    altered[0]["title"] = "different"
    with pytest.raises(Hold, match="MANIFEST_MISMATCH"):
        paper_review.render(altered, result)
    claim = result["rows"][0]["proof"]["claims"][0]
    claim["field"] = "summary"
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        paper_review.render(papers(), result)
    claim["field"] = "title"
    result["rows"][0]["article"]["title"] = "内容が異なる記事"
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        paper_review.render(papers(), result)


def test_closed_and_unapproved(env, monkeypatch):
    assert env.invoke(extra="override")["result"] == "INVALID_OUTPUT"
    assert env.invoke(papers=[])["result"] == "MANIFEST_MISMATCH"
    for deadline in ("", AT.isoformat(), (AT + timedelta(minutes=31)).isoformat()):
        monkeypatch.setenv("PJT03_READ_UNTIL", deadline)
        assert env.invoke()["result"] == "WINDOW_CLOSED"
    assert not env.sent and not env.store.get(*app.LOCK)


@pytest.mark.parametrize(
    "fail", ["AUTH_BLOCKED", "BILLING_BLOCKED", "OUTCOME_UNKNOWN", "USAGE_UNKNOWN", "COST_OVERRUN"]
)
def test_error_stops_every_subsequent_request(env, monkeypatch, fail):
    def failed(*a, **kw):
        env.sent.append("select")
        if fail == "OUTCOME_UNKNOWN":
            raise TimeoutError("fake confidential content")
        if fail == "USAGE_UNKNOWN":
            return models.WireReply(200, {})
        if fail == "COST_OVERRUN":
            return models.WireReply(200, {})
        return models.WireReply(
            401 if fail == "AUTH_BLOCKED" else 429,
            {},
            "api_key_spend_limit_exceeded" if fail == "BILLING_BLOCKED" else "",
        )

    monkeypatch.setattr(models, "send_once", failed)
    usage = Usage(100, 6000, 0, 0, 0) if fail == "COST_OVERRUN" else None
    monkeypatch.setattr(models, "decode_reply", lambda *a: (None, usage))
    result = env.invoke()
    assert result["stop"] == fail and env.sent == ["select"]
    assert all(r["status"] == "HELD" and "article" not in r for r in result["rows"])
    assert bool(result["pending_micro_usd"]) == fail.endswith("UNKNOWN")
    assert "confidential" not in repr(result)
    assert env.invoke()["result"] == "ALREADY_STARTED"


@pytest.mark.parametrize(
    ("change", "category"),
    [
        ("value", "VALUE_UNMATCHED"),
        ("unit", "UNIT_DIFFERENCE"),
        ("points", "UNIT_DIFFERENCE"),
        ("reference", "OUTSIDE_EVIDENCE"),
    ],
)
def test_number_hold_is_explainable_without_the_text(env, monkeypatch, change, category):
    def altered(*args, **kwargs):
        reply = env.send(*args, **kwargs)
        body = json.loads(reply.body["text"])
        if env.sent[-1] == "article" and change != "reference":
            replacement = {"value": "999%", "unit": "84件", "points": "84パーセントポイント"}
            body["summary"] = body["summary"].replace("84%", replacement[change])
        if env.sent[-1] == "check" and change == "reference":
            body["claims"][2]["evidence"] = [1]
        reply.body["text"] = json.dumps(body)
        return reply

    monkeypatch.setattr(models, "send_once", altered)
    row = env.invoke()["rows"][0]
    assert row["status"] == "HELD" and row["reason"] == "NUMBER_MISMATCH"
    assert row["check_origin"] == "validation"
    assert row["number_check"] == dict(field="summary", sentence=2, kind="fact", category=category)
    assert not {"article", "question", "proof"}.intersection(row)


def test_wrong_proof_and_bad_question_never_escape(env, monkeypatch):
    def altered(*a, **kw):
        reply = env.send(*a, **kw)
        if env.sent[-1] == "check" and env.sent.count("check") == 1:
            reply.body["text"] = json.dumps(dict(SAMPLE["responses"]["check"], reference="wrong"))
        if env.sent[-1] == "question":
            reply.body["text"] = "{}"
        return reply

    monkeypatch.setattr(models, "send_once", altered)
    first, second, *_ = env.invoke()["rows"]
    assert first["reason"] == "REVISION_MISMATCH" and "article" not in first
    assert (
        "article" in second
        and second["question_issue"] == "MODEL_ABSTAINED"
        and "question" not in second
    )
    assert env.sent.count("question") == 2


def test_manual_continue_only_after_the_one_unresolved_selection(env, monkeypatch):
    monkeypatch.setattr(
        models, "send_once", lambda *a, **kw: models.WireReply(400, {}, "invalid_request_error")
    )
    result = env.invoke()
    assert result["calls"][0]["category"] == "invalid_request_error"
    after = dict(cost_day=AT.date().isoformat(), request_hash=result["calls"][0]["request_hash"])
    monkeypatch.setattr(models, "send_once", env.send)
    assert (
        env.invoke(continue_after=dict(after, request_hash="other"))["result"]
        == "CONTINUATION_DENIED"
    )
    env.clock.advance(80)
    result = env.invoke(continue_after=after)
    assert result["result"] == "FINISHED"
    assert result["carried_micro_usd"] == result["pending_micro_usd"] == 1792
    assert result["allocated_micro_usd"] == pilot.ceiling()
    assert result["rows"][0]["reason"] == "OUTCOME_UNKNOWN"
    assert len(result["calls"]) == 18 and all(
        call["id"] != papers()[0]["id"] for call in result["calls"]
    )
    assert env.store.get("PILOT", "FIRST")["pending_micro_usd"] == 1792
    assert env.invoke(continue_after=after)["result"] == "CONTINUATION_DENIED"
    assert len(env.sent) == 18


def test_expired_or_changed_permission_prevents_next_send(env, monkeypatch):
    def revoke(*a, **kw):
        reply = env.send(*a, **kw)
        env.clock.advance(1200)
        return reply

    monkeypatch.setattr(models, "send_once", revoke)
    result = env.invoke()
    assert len(env.sent) == 1 and result["rows"][1]["reason"] == "WINDOW_CLOSED"


def test_daily_article_instructions_do_not_change_the_judge_or_pilot():
    extra = (pilot.ROOT / "prompts/daily-article.txt").read_text().strip()
    assert extra and extra in pilot.instruction("article", daily=True)
    for stage in ("select", "article", "question", "check"):
        assert extra not in pilot.instruction(stage)
        assert extra not in pilot.instruction(stage, daily=True, release=True)
        if stage != "article":
            assert extra not in pilot.instruction(stage, daily=True)


def test_limit_reached_during_reservation_is_not_a_quality_hold():
    batch = pilot.load_batch(papers(), manifest(papers()))[:1]

    def invoke(event, stage, **payload):
        if stage == "article":
            raise Hold("DRAFT_LIMIT")
        assert stage == "select"
        return SAMPLE["responses"][stage]

    (row,) = pilot.edit_events(batch, "fixture", AT, invoke, refill=True)
    assert (row["status"], row["reason"]) == ("DEFERRED", "DRAFT_LIMIT")


@pytest.mark.parametrize("refill", [True, False])
def test_daily_copy_gate_precedes_draft_budget(refill):
    batch = pilot.load_batch(papers(), manifest(papers()))[:5]
    calls = []

    def invoke(event, stage, **payload):
        calls.append((event.event_id, stage))
        result = SAMPLE["responses"][stage]
        if stage == "select" and event == batch[0]:
            return dict(result, reason="原文 " + " ".join(event.lead.facts))
        if stage == "check":
            return dict(result, reference=payload["reference"])
        return result

    rows = pilot.edit_events(batch, "fixture", AT, invoke, refill=refill)
    assert rows[0]["reason"] == "COPY_REVIEW" and not rows[0].get("selection")
    assert [stage for key, stage in calls if key == batch[0].event_id] == ["select"]
    assert sum(stage == "article" for _, stage in calls) == 3
    assert sum(row["status"] == "DRAFT" for row in rows) == 3


@pytest.mark.parametrize(("stage", "field"), [("select", "reason"), ("article", "summary")])
def test_text_hold_keeps_only_the_category(env, monkeypatch, stage, field):
    def altered(*args, **kwargs):
        reply = env.send(*args, **kwargs)
        if env.sent[-1] == stage:
            body = json.loads(reply.body["text"])
            body[field] += "送信先は sample.invalid です。"
            reply.body["text"] = json.dumps(body)
        return reply

    monkeypatch.setattr(models, "send_once", altered)
    row = env.invoke()["rows"][0]
    assert row["reason"] == "UNSAFE_TEXT"
    assert row["unsafe_text"] == "DOMAIN"
    assert "sample.invalid" not in json.dumps(row)
