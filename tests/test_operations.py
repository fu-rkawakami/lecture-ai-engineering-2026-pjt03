"""No network, real AWS identities, API keys, or personal material."""

import json
import os
import re
from contextlib import closing
from datetime import UTC, datetime, timedelta
from itertools import pairwise

import pytest
from moto import mock_aws
from test_daily_cycle import EVENING, MORNING
from test_daily_harvest import issue, item

from pjt03.adapters import models
from pjt03.adapters.dynamo import Conflict, Store
from pjt03.adapters.dynamo import test_client as fixture_client
from pjt03.adapters.feed_http import HttpsFeed
from pjt03.common.clock import JST, FixtureClock
from pjt03.common.config import OperationsLedger
from pjt03.daily.scope import exclusions
from pjt03.editorial.paper_pilot import TERMS
from pjt03.editorial.selection import ROOT, Hold
from pjt03.operations import api, probe, runtime, worker
from pjt03.reader.contract import ApiError
from pjt03.run_control.costs import ROUTES, Usage


@pytest.fixture
def env(monkeypatch):
    for k, v in dict(
        TABLE=OperationsLedger.table,
        PURPOSE="daily",
        UNTIL="2027-02-26T00:00:00Z",
        API_ID="example001",
        CLIENT_ID="client",
        OWNER_SUB="owner",
        ISSUER="issuer",
        LIVE_ENABLED="true",
        PROBE_ROLE="job",
        ACCOUNT_ID="000000000000",
    ).items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        c = fixture_client()
        c.create_table(
            TableName=OperationsLedger.table,
            KeySchema=[
                dict(AttributeName="pk", KeyType="HASH"),
                dict(AttributeName="sk", KeyType="RANGE"),
            ],
            AttributeDefinitions=[dict(AttributeName=k, AttributeType="S") for k in ("pk", "sk")],
            BillingMode="PAY_PER_REQUEST",
        )
        yield Store(c, OperationsLedger()), FixtureClock(EVENING)


def call(env, path, body=None, **kwargs):
    """Use the API, or the code behind it where only December's own screens were closed."""
    if env[0].settings.purpose == "early" and "MANUAL_ENABLED" not in os.environ:
        result = december(*env, path, body, **kwargs)
        return json.loads(json.dumps(result, ensure_ascii=False))
    return dispatch(env, path, body, **kwargs)


def december(store, clock, path, body, user="owner", query="", groups=None):
    """The desk and reader code on December's ledger, without the entrance that is now closed."""
    from pjt03.operations import console, products

    method = "GET" if body is None else "POST"
    area, _, name = path.partition("/")
    if user != ("probe" if area == "probe" else os.environ["OWNER_SUB"]):
        raise ApiError(403, "FORBIDDEN")
    if area == "admin" and name.startswith("products/"):
        name = name.removeprefix("products/")
        return products.route(store, clock, user, method, name, body or {})
    if area == "admin":
        return console.route(store, clock, name, method, body or {})
    if name == "session":
        return dict(role="operator", private_features=True)
    role = "monitor" if area == "probe" else "operator"
    event = dict(headers={"content-type": "application/json"}, body=json.dumps(body))
    subject = "" if area == "probe" else user
    return api.browse(store, clock, subject, role, method, name, api._query(query), event)


def dispatch(env, path, body=None, user="owner", query="", groups="[readers]", run=None):
    headers = {"content-type": "application/json"}
    if os.environ.get("MANUAL_ENABLED") == "true":
        # The screens send back the run they were opened with.
        run = run or env[0].get("MANUAL#SETUP", "OWNER_RUN").get("run_id", "")
        headers["x-manual-run"] = run
    ctx = dict(
        apiId="example001",
        http=dict(method="GET" if body is None else "POST"),
        authorizer={
            "jwt": dict(
                claims=dict(
                    sub=user,
                    token_use="access",
                    client_id="client",
                    iss="issuer",
                    scope="openid",
                    **{"cognito:groups": groups},
                )
            )
        },
    )
    if user == "probe":
        ctx["authorizer"] = dict(
            iam=dict(userArn="arn:aws:sts::000000000000:assumed-role/job/test")
        )
    result = api.dispatch(
        *env,
        dict(
            requestContext=ctx,
            rawPath="/api/" + path,
            rawQueryString=query,
            headers=headers,
            body=json.dumps(body),
        ),
        operator=path.startswith("admin/"),
    )
    return json.loads(json.dumps(result, ensure_ascii=False))


def registration():
    records = {
        k: [{"canonical_url": f"https://arxiv.org/abs/2612.{i:05d}"}]
        for i, k in enumerate(["development", "comparison", "evaluation"], 1)
    }
    records["rehearsal"] = []
    return dict(
        permit=dict(
            policy_id="test",
            purpose="daily",
            source="arxiv_cs_cl",
            basis=TERMS,
            expires_at=(MORNING + timedelta(days=16)).isoformat(),
            fetch=True,
            metadata=True,
            excluded_event_ids=exclusions(records, "daily")["excluded_event_ids"],
            retain_abstract=True,
            openai_paid=True,
            google_paid=True,
            aws_web=True,
            limit_micro_usd=1_000_000,
        ),
        prior=dict(blocked=False, active=False, next_allowed_at=0, retry_at=0),
        exclusions=records,
    )


def start(env):
    call(env, "admin/setup", registration())
    call(env, "admin/control", dict(revision=1, enabled=True))


def wake(env):
    return worker.execute(*env, dict(scheduled_at=env[1].now().isoformat()))["state"]


def mock_services(env, monkeypatch, make_item=item, *, legacy=True):
    # Replay the original five-field fixtures, including their separately approved quizzes.
    if legacy:
        monkeypatch.setattr("pjt03.daily.policy.NEW_ARTICLE_FORMAT", "legacy")
    _, clock = env
    sample = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_text())[0]
    calls = []

    def feed(self, source, headers):
        calls.append("rss")
        return issue(
            make_item(clock.at, title=sample["title"], abstract=" ".join(sample["facts"])),
            at=clock.at,
        )

    def send(route, instruction, data, max_outputs, *, api_key, stage=None, legacy_selection=False):
        payload = json.loads(data)
        stage = stage or (
            next(k for k in ("select", "check") if ROUTES[k] == route)
            if route in (ROUTES["select"], ROUTES["check"])
            else ("article" if "selection" in payload else "question")
        )
        assert api_key == "fixture-" + route.provider
        calls.append(stage)
        result = sample["responses"][stage]
        if stage == "select":
            assert legacy_selection == ("topics" in payload)
        if stage == "select" and "topics" not in payload:
            result = {
                k: v for k, v in result.items() if k not in ("related", "topic", "nearest_topic")
            }
        if stage == "check":
            result = dict(result, reference=payload["reference"])
        return models.WireReply(200, dict(text=json.dumps(result, ensure_ascii=False)))

    monkeypatch.setattr(HttpsFeed, "get", feed)
    monkeypatch.setattr(models, "send_once", send)
    monkeypatch.setattr(runtime, "credential", lambda provider: "fixture-" + provider)
    monkeypatch.setattr(
        models, "decode_reply", lambda route, reply: (reply.body["text"], Usage(300, 150, 5, 0, 0))
    )

    def get(*, day=None, entry=None):
        return call(
            env,
            "probe/news" + ("/" + entry if entry else ""),
            user="probe",
            query=f"since={day}&through={day}" if day else "",
        )

    monkeypatch.setattr(probe, "get", get)
    return calls


def test_cloud_cycle(env, monkeypatch):
    store, clock = env
    calls = mock_services(env, monkeypatch)
    assert wake(env) == "NOT_CONFIGURED"
    start(env)
    assert wake(env) == "DONE"
    assert wake(env) == "DUPLICATE"
    assert calls == ["rss", "select", "article", "check", "question"]
    (draft,) = call(env, "admin/desk")["articles"]
    key = draft["id"]
    assert not call(env, "v1/news")["items"]
    decision = dict(
        id=key,
        version=draft["version"],
        action="approve_both",
        confirmed=True,
        confirmed_article_format="legacy",
        reason="照合済み",
    )
    call(env, "admin/decision", decision)
    with pytest.raises(Hold):
        call(env, "admin/decision", decision)
    clock.at = MORNING
    assert wake(env) == "PUBLISHED"
    assert not list(store.query("OP", ""))
    # Exercise the reader with the same key restrictions as the deployed role.
    policy = (ROOT / "infra/operations/runtime.tf").read_text()
    reads, writes = [
        ["DAILY#" + key for key in json.loads(line)]
        for line in re.findall(r"web_(?:reads|writes)\s*= (\[.*?\])", policy)
    ]

    def check_keys(params, model, **kw):
        op = model.name
        if op == "Query":
            pk = params["ExpressionAttributeValues"][":pk"]
        elif op == "TransactWriteItems":
            for action in params["TransactItems"]:
                if "ConditionCheck" in action:
                    assert action["ConditionCheck"]["Key"]["pk"]["S"] in reads
                else:
                    assert action["Put"]["Item"]["pk"]["S"] in writes
            return
        else:
            pk = params["Key"]["pk"]
        assert pk["S"] in (reads if op in ("GetItem", "Query") else writes)

    events = store.client.meta.events
    events.register("before-parameter-build.dynamodb.*", check_keys)
    assert call(env, "v1/news", user="reader")["items"][0]["entry_id"] == key
    day = MORNING.date().isoformat()
    with monkeypatch.context() as window:
        window.setattr(api, "WEB_DAYS", (day,))
        call(env, "v1/news", user="reader")
        call(env, "v1/news", user="owner")
        assert store.get("STATS", day + "#LIST")["lists"] == 1
    monitored = call(env, "probe/news/" + key, user="probe")
    assert monitored["kind"] == "read_only" and "operation" not in monitored
    detail = call(env, "v1/news/" + key, user="reader")
    assert "facts" not in detail and "solution" not in detail
    sub = dict(
        entry_id=key,
        entry_version=detail["article"]["entry_version"],
        question_version=detail["question"]["question_version"],
        operation_id=detail["operation"]["operation_id"],
        choice=0,
        reason=1,
    )
    url = "v1/practice/" + detail["question"]["question_id"] + "/answers"
    with pytest.raises(ApiError):
        call(env, url, sub, user="another")
    assert not call(env, url, sub, user="reader")["already_counted"]
    assert call(env, url, dict(sub, reason=2), user="reader")["already_counted"]
    # Operator previews use the reader UI, but never contribute to reader totals.
    preview = call(env, "v1/news/" + key, user="owner")
    answer = dict(sub, operation_id=preview["operation"]["operation_id"])
    assert not call(env, url, answer, user="owner")["already_counted"]
    assert store.get("STATS", day + "#" + key)["views"] == 1
    call(env, "v1/news/" + key, user="reader")
    assert len(list(store.query("STATS", MORNING.date().isoformat() + "#ANSWERS#"))) == 1
    events.unregister("before-parameter-build.dynamodb.*", check_keys)
    clock.advance(900)
    with pytest.raises(ApiError) as late:
        call(env, url, sub, user="reader")
    assert late.value.code == "OPERATION_EXPIRED"
    assert wake(env) == "OK"
    info = call(env, "admin/desk")
    assert info["metrics"]["answers"] == 1
    assert info["metrics"]["views"] == 2
    assert info["metrics"]["last_monitor"] == "OK"
    assert not info["articles"][0]["facts"]
    assert len(call(env, "admin/report")["operations"]["charges"]) == 4
    del decision["confirmed_article_format"]
    call(
        env, "admin/decision", dict(decision, version=info["articles"][0]["version"], action="hide")
    )
    assert not call(env, "v1/news")["items"]
    assert len(calls) == 5
    clock.advance(86400)
    assert call(env, "admin/desk")["metrics"]["last_monitor"] == "本日未確認"
    clock.advance(16 * 86400)
    assert wake(env) == "EXPIRED"
    assert not store.get("NEWS", key)


def test_pause_and_expiry(env, monkeypatch):
    store, clock = env
    initial = registration()
    initial["permit"]["local_web"] = initial["permit"].pop("aws_web")
    with pytest.raises(Hold):
        call(env, "admin/setup", initial)
    initial = registration()
    initial["prior"]["active"] = True
    with pytest.raises(Hold):
        call(env, "admin/setup", initial)
    call(env, "admin/setup", registration())
    assert wake(env) == "DISABLED"
    monkeypatch.setenv("LIVE_ENABLED", "false")
    with pytest.raises(Hold):
        call(env, "admin/control", dict(enabled=True, revision=1))
    monkeypatch.setenv("LIVE_ENABLED", "true")
    call(env, "admin/control", dict(enabled=True, revision=1))
    permit = runtime.active(store, clock.now())
    call(env, "admin/control", dict(enabled=False, revision=2))
    assert wake(env) == "DISABLED"
    with pytest.raises(Hold):
        permit.check(clock.now())
    with pytest.raises(Conflict):
        store.commit(dict(pk="NEWS", sk="example"), active_grant=permit.grant)
    with pytest.raises(Hold):
        call(env, "admin/control", dict(enabled=True, revision=2))
    call(env, "admin/control", dict(enabled=True, revision=3))
    assert store.get("SETUP", "READY")["revision"] == 4
    assert [r["enabled"] for r in store.query("CONTROL", "AUDIT#")] == [True, False, True]


def test_permissions_and_sources(env):
    for path in ["admin/desk", "admin/costs", "admin/report", "probe/news"]:
        with pytest.raises(ApiError) as err:
            call(env, path, user="reader")
        assert err.value.status == 403
    with pytest.raises(ApiError):
        call(env, "v1/session", user="unauthorized", groups="nonreaders")
    assert call(env, "v1/session", user="person") == {"role": "reader"}
    assert call(env, "v1/session", groups="") == {"role": "operator"}
    source = dict(id="", revision=0, enabled=True, name="研究速報", url="https://example.org/feed")
    with pytest.raises(ValueError):
        call(env, "admin/source", dict(source, url="https://127.0.0.1/news"))
    call(env, "admin/source", source)
    (saved,) = call(env, "admin/desk")["sources"]
    call(env, "admin/source", dict(saved, enabled=False))
    with pytest.raises(Hold):
        call(env, "admin/source", saved)
    assert wake(env) == "NOT_CONFIGURED"


def test_secret_provider_and_environment(env, monkeypatch):
    # Local keys must not be used on Lambda, even if present.
    monkeypatch.setenv("PJT03_OPENAI_KEY", "unused")
    monkeypatch.setenv("OPENAI_SECRET_ARN", "test-openai")
    monkeypatch.setenv("GEMINI_SECRET_ARN", "test-google")
    with closing(runtime.client("secretsmanager")) as manager:
        for provider, prefix in (("google", "g-"), ("openai", "sk-")):
            value = prefix + "a" * 32
            manager.create_secret(Name="test-" + provider, SecretString=value)
            assert runtime.credential(provider) == value
    monkeypatch.setenv("OPENAI_SECRET_ARN", "test-google")
    with pytest.raises(Hold):
        runtime.credential("openai")
    monkeypatch.setenv("LIVE_ENABLED", "false")
    with pytest.raises(Hold):
        runtime.credential("google")


def test_costs_scoped_to_reservation_month(env):
    store, clock = env
    with pytest.raises(ApiError):
        call(env, "admin/costs")
    start(env)
    # UTC February 2 is already February 3 in Japan.
    clock.at = clock.at.replace(month=2, day=2, hour=16, minute=0, tzinfo=UTC)
    for day, amount in (("01-31", 101), ("02-01", 11), ("02-03", 5), ("02-04", 55)):
        store.commit(
            dict(
                pk="PROBE_DAY#2027-" + day,
                sk="TOTAL",
                spent_micro_usd=amount + 7,
                reserved_micro_usd=2,
                providers=dict(
                    openai=dict(spent=amount, reserved=2), google=dict(spent=7, reserved=0)
                ),
            )
        )
    result = call(env, "admin/costs")
    assert result["day"] == "2027-02-03"
    assert not result["incomplete"]
    assert result["total"] == dict(
        today=12, reserved=2, month=30, month_reserved=4, ceiling=1_000_000
    )
    assert result["providers"]["openai"] == dict(
        today=5, reserved=2, month=16, month_reserved=4, ceiling=1_000_000
    )
    assert result["providers"]["google"]["month"] == 14
    assert call(env, "admin/desk")["metrics"]["spent_micro_usd"] == result["total"]["today"]
    with pytest.raises(ApiError):
        call(env, "admin/costs", query="day=2027-02-01")
    clock.at = clock.at.replace(month=1, day=31)
    assert call(env, "admin/costs")["total"]["month"] == 18
    clock.at = clock.at.replace(day=30, hour=12)
    assert call(env, "admin/costs")["total"]["month"] == 0


DEPLOYMENT_TIMES = {
    "early_stop": datetime(2026, 12, 28, tzinfo=JST),
    "owner_stop": datetime(2027, 1, 1, tzinfo=JST),
    "owner_extension_stop": datetime(2027, 1, 11, tzinfo=JST),
    "daily_start": datetime(2027, 2, 7, 18, tzinfo=JST),
    "search_end": datetime(2027, 2, 21, 6, 45, tzinfo=JST),
    "daily_watch_end": datetime(2027, 2, 21, 7, 21, tzinfo=JST),
    "course_deadline": datetime(2027, 3, 1, 12, tzinfo=JST),
}


def test_deployment_boundary_matches_authorized_owner_window():
    from pjt03.common.clock import CANDIDATE_START
    from pjt03.daily import early, policy
    from pjt03.daily.harvest import DAILY_START
    from pjt03.entrypoints import journal
    from pjt03.operations import preview

    start = datetime.combine(DAILY_START.date(), early.opening("daily"), JST)
    last = start + timedelta(days=14)
    times = (
        early.STOP,
        policy.OWNER_STOP,
        policy.OWNER_EXTENSION_STOP,
        start,
        last.replace(hour=6, minute=45),
        last.replace(hour=7, minute=21),
        policy.COURSE_DEADLINE,
    )
    assert times == tuple(DEPLOYMENT_TIMES.values())
    assert all(a < b for a, b in pairwise(times))
    assert preview.STOP == int(early.STOP.timestamp())
    # Same calendar boundary, independently authorized lifetimes.
    assert journal.STOP == early.STOP == CANDIDATE_START


@pytest.mark.parametrize("name", DEPLOYMENT_TIMES)
def test_deployment_local_matches_jst(name):
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    main = (root / "infra/operations/main.tf").read_text()
    lines = [line.split() for line in main.splitlines()]
    expected = DEPLOYMENT_TIMES[name].astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert [name, "=", f'"{expected}"'] in lines


def test_cleanup_is_repeatable_with_runtime_stopped(env, monkeypatch):
    from pjt03.operations.worker import execute

    store, clock = env
    call(env, "admin/setup", registration())
    store.commit(dict(pk="NEWS", sk="expired"), dict(pk="DECISION", sk="expired", reason="remove"))
    monkeypatch.setenv("LIVE_ENABLED", "false")
    clock.advance(60 * 86400)
    assert execute(store, clock, {}, lane="job") == {"state": "EXPIRED", "removed": 2}
    assert store.get("SETUP", "READY")["revoked"]
    assert not store.get("NEWS", "expired")
    assert "reason" not in store.get("DECISION", "expired")
    assert execute(store, clock, {}, lane="job") == {"state": "EXPIRED", "removed": 0}


@pytest.mark.parametrize("stop_in", [900, 60])
def test_operation_expiry_matches_stored_seconds_and_deployment(env, monkeypatch, stop_in):
    from datetime import datetime

    store, clock = env
    mock_services(env, monkeypatch)
    start(env)
    assert wake(env) == "DONE"
    (draft,) = call(env, "admin/desk")["articles"]
    key = draft["id"]
    call(
        env,
        "admin/decision",
        dict(
            id=key,
            version=draft["version"],
            action="approve_both",
            confirmed=True,
            confirmed_article_format="legacy",
            reason="照合済み",
        ),
    )
    clock.at = MORNING
    assert wake(env) == "PUBLISHED"
    clock.at += timedelta(milliseconds=700)
    expected = MORNING + timedelta(seconds=stop_in)
    if stop_in < 900:
        monkeypatch.setattr(api, "ends_at", lambda store: int(expected.timestamp()) * 1000 + 900)
    detail = call(env, "v1/news/" + key, user="reader")
    op = detail["operation"]
    assert datetime.fromisoformat(op["operation_expires_at"]) == expected
    (saved,) = store.query("OP", "")
    assert saved["expires_at"] == int(expected.timestamp())
    body = dict(
        entry_id=key,
        entry_version=detail["article"]["entry_version"],
        question_version=detail["question"]["question_version"],
        operation_id=op["operation_id"],
        choice=0,
        reason=1,
    )
    url = "v1/practice/" + detail["question"]["question_id"] + "/answers"
    clock.at = expected - timedelta(milliseconds=1)
    assert not call(env, url, body, user="reader")["already_counted"]
    if stop_in == 900:
        clock.at = expected
        with pytest.raises(ApiError, match="OPERATION_EXPIRED"):
            call(env, url, body, user="reader")


def test_dashboard_links_the_morning_monitor_after_evening_rollover(env):
    store, clock = env
    start(env)
    day = MORNING.date().isoformat()
    grant = store.get("SETUP", "READY")["grant"]
    store.commit(
        dict(pk="NIGHT", sk=day, grant=grant, state="PARTIAL"),
        dict(pk="MONITOR", sk=day, state="CHECK_REQUIRED", reason="PARTIAL"),
    )
    clock.at = MORNING + timedelta(hours=12)
    data = call(env, "admin/desk")
    assert data["metrics"]["monitor_day"] == day
    assert data["metrics"]["last_monitor"] == "CHECK_REQUIRED"
    today, tomorrow = data["insights"]["days"][-2:]
    assert today["day"] == day and today["monitor"] == "CHECK_REQUIRED"
    assert today["monitor_note"] == "選定・原稿作成の一部が完了しませんでした。"
    assert tomorrow["monitor"] is None and "monitor_note" not in tomorrow
