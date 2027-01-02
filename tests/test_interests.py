"""Fictional readers through the deployed JWT/IAM routes, backed by Moto."""

import json
from datetime import timedelta

import pytest
from manual_case import add_to_issue, current
from test_admin_openapi import contract as contract
from test_daily_cycle import MORNING
from test_early_operations import isolated as isolated
from test_operations import call, mock_services, start, wake
from test_operations import env as env
from test_operator_quality import save
from test_shared_api import draft as draft
from test_six_articles import approval, script

from pjt03.adapters.dynamo import Conflict
from pjt03.common.config import Hold
from pjt03.daily.approval import article_seal
from pjt03.daily.desk import Desk, minute
from pjt03.operations import api, shared_run, trial
from pjt03.reader.contract import ApiError, validate

ONE, TWO = "fictional-reader-one", "fictional-reader-two"


@pytest.fixture
def published(env, monkeypatch):
    script(monkeypatch, mock_services(env, monkeypatch, legacy=False))
    start(env)
    assert wake(env) == "DONE"
    (article,) = call(env, "admin/desk")["articles"]
    call(env, "admin/decision", approval(article))
    env[1].at = MORNING
    assert wake(env) == "PUBLISHED"
    return call(env, "v1/news/" + article["id"], user=ONE)["article"]


def choice(env, article, value=None, user=ONE):
    path = "v1/news/" + article["entry_id"] + "/interest"
    version = article["entry_version"]
    if value is None:
        result = call(env, path, user=user, query="entry_version=" + version)
    else:
        result = call(env, path, dict(entry_version=version, interested=value), user=user)
    validate("InterestState", result)
    assert (result["entry_id"], result["entry_version"]) == (article["entry_id"], version)
    return result["interested"]


def test_private_idempotent_and_anonymous_totals(env, published, contract):
    store, _ = env
    assert not choice(env, published)
    assert not choice(env, published, False)
    assert not list(store.query("OP", "INTEREST#"))
    assert choice(env, published, True)
    assert choice(env, published, True)
    assert choice(env, published)
    assert not choice(env, published, user=TWO)
    assert choice(env, published, True, TWO)
    board = call(env, "admin/desk")
    contract.validate(board)
    article = {k: published[k] for k in ("entry_id", "entry_version", "title", "primary")}
    assert board.pop("interests") == dict(
        scope="daily",
        articles=[dict(article, count=2)],
        lectures=[dict(primary=article["primary"], count=2)],
    )
    contract.validate(board)  # old response
    assert board["metrics"]["views"] == 1
    ops = list(store.query("OP", "INTEREST#"))
    (stat,) = store.query("STATS", "INTEREST#")
    assert set(stat) == {"pk", "sk", "count", "revision", "expires_at"}
    for row in [*ops, stat]:
        assert row["expires_at"] == int((MORNING + timedelta(days=16)).timestamp())
        for text in (ONE, TWO, published["title"], published["entry_id"]):
            assert text not in json.dumps(row, ensure_ascii=False)
    tokens = [t for op in ops for t in op["tokens"]]
    assert len(set(tokens)) == 2
    serialized = json.dumps(call(env, "admin/desk"))
    assert all(t not in serialized for t in tokens)
    for _ in range(2):
        assert not choice(env, published, False)
    assert choice(env, published, user=TWO)
    assert call(env, "admin/desk")["interests"]["articles"][0]["count"] == 1
    assert not choice(env, published, False, TWO)
    assert all(not op["tokens"] for op in store.query("OP", "INTEREST#"))
    board = call(env, "admin/desk")
    assert board["interests"] == dict(scope="daily", articles=[], lectures=[])
    assert board["metrics"]["views"] == 1


def test_lecture_totals_sum_articles_without_linking_the_reader(env, published):
    store, _ = env
    primary = published["primary"]
    other = primary % 13 + 1
    assert choice(env, published, True)
    for rank, lecture in enumerate((primary, other), 2):
        row = store.get("NEWS", published["entry_id"])
        key = str(rank) * 64
        row.pop("revision")
        row.update(sk=key, rank=rank, published_revision=1)  # A new row, published as it is.
        row["item"].update(id=key, primary=lecture, title=f"架空の記事{rank}")
        row["selection"]["primary"] = lecture
        row["seal"] = article_seal(row)
        store.commit(row)
        add_to_issue(store, row)
        item = call(env, "v1/news/" + key, user=ONE)["article"]
        assert choice(env, item, True)
    summary = call(env, "admin/desk")["interests"]
    assert len(summary["articles"]) == 3
    assert {r["primary"]: r["count"] for r in summary["lectures"]} == {primary: 2, other: 1}
    assert len({t for op in store.query("OP", "INTEREST#") for t in op["tokens"]}) == 3


def test_manual_isolated_real_deadline(isolated, draft, contract):
    assert save(isolated, draft, "approve_both")["ok"]
    run = current(isolated)
    shared_run.move(run, minute(run.day, 7))
    scoped, clock, permit = shared_run.session(current(isolated))
    Desk(scoped, clock, permit).publish()
    article = call(isolated, "v1/news/" + draft["id"])["article"]
    assert choice(isolated, article, True, "owner")
    assert choice(isolated, article, user="owner")
    board = call(isolated, "admin/desk")
    contract.validate(board)
    assert board["interests"]["scope"] == "manual"
    assert board["interests"]["articles"][0]["count"] == board["metrics"]["views"] == 1
    for pk in ("OP", "STATS"):
        (row,) = scoped.query(pk, "INTEREST#")
        assert row["expires_at"] == scoped.get("NEWS", draft["id"])["retention_until"]
        assert not list(isolated[0].query(pk, ""))
    assert not choice(isolated, article, False, "owner")
    assert not call(isolated, "admin/desk")["interests"]["lectures"]


def interrupt_write(store, monkeypatch, before):
    write = store.client.transact_write_items

    def race(**kwargs):
        monkeypatch.setattr(store.client, "transact_write_items", write)
        actions = kwargs["TransactItems"]
        assert {a["Put"]["Item"]["pk"]["S"] for a in actions if "Put" in a} == {
            "DAILY#OP",
            "DAILY#STATS",
        }
        assert {
            a["ConditionCheck"]["Key"]["pk"]["S"] for a in actions if "ConditionCheck" in a
        } == {
            "DAILY#NEWS",
            "DAILY#SETUP",
            "DAILY#TRIAL",
        }
        before()
        return write(**kwargs)

    monkeypatch.setattr(store.client, "transact_write_items", race)


@pytest.mark.parametrize("concurrent,expected", [(ONE, 1), (TWO, 2)])
def test_racing_readers_and_duplicate_cancellation(
    env, published, monkeypatch, concurrent, expected
):
    store, _ = env
    for value, count in [(True, expected), (False, 0)]:
        interrupt_write(
            store, monkeypatch, lambda value=value: choice(env, published, value, concurrent)
        )
        assert choice(env, published, value) == value
        (stat,) = store.query("STATS", "INTEREST#")
        assert (
            stat["count"] == count == sum(len(r["tokens"]) for r in store.query("OP", "INTEREST#"))
        )


@pytest.mark.parametrize("change", ["withdrawn", "revision", "paused", "trial"])
def test_atomic_publication_and_permission_checks(env, published, monkeypatch, change):
    store, _ = env
    key = published["entry_id"]

    def invalidate():
        if change == "trial":
            store.commit(dict(pk=trial.CONFIG, sk=trial._id(ONE)))
        elif change == "paused":
            store.commit(dict(store.get("SETUP", "READY"), paused=True))
        else:
            news = store.get("NEWS", key)
            if change == "withdrawn":
                news["archived_at"] = 1
            else:
                news["published_revision"] = news["revision"] + 1
            store.commit(news)

    interrupt_write(store, monkeypatch, invalidate)
    with pytest.raises((ApiError, Hold)) as exc:
        choice(env, published, True)
    if change == "paused":
        assert isinstance(exc.value, Hold) and exc.value.reason == "PERMISSION_CHANGED"
    else:
        assert exc.value.status == {"withdrawn": 404, "revision": 409, "trial": 403}[change]
    assert not list(store.query("OP", "INTEREST#"))
    assert not list(store.query("STATS", "INTEREST#"))


def test_public_version_replacement_and_withdrawal(env, published):
    store, _ = env
    key = published["entry_id"]
    news = store.get("NEWS", key)
    news.setdefault("published_revision", news["revision"])
    store.commit(news)  # storage-only revision
    assert choice(env, published, True)
    news["published_revision"] = news["revision"] + 1
    store.commit(news)
    for value in (None, True, False):
        with pytest.raises(ApiError) as exc:
            choice(env, published, value)
        assert exc.value.status == 409
    assert not call(env, "admin/desk")["interests"]["articles"]
    new = call(env, "v1/news/" + key, user=ONE)["article"]
    assert not choice(env, new)
    assert choice(env, new, True)
    assert len({t for op in store.query("OP", "INTEREST#") for t in op["tokens"]}) == 2
    assert len(call(env, "admin/desk")["interests"]["articles"]) == 1
    store.commit(dict(news, archived_at=1))
    assert not call(env, "admin/desk")["interests"]["lectures"]
    for value in (None, False):
        with pytest.raises(ApiError) as exc:
            choice(env, new, value)
        assert exc.value.status == 404


def test_expired_rows_before_physical_removal_and_grant_end(env, published):
    store, clock = env
    assert choice(env, published, True)
    for pk in ("OP", "STATS"):
        (row,) = store.query(pk, "INTEREST#")
        store.commit(dict(row, expires_at=int(clock.now().timestamp())))
    assert not choice(env, published)
    assert not call(env, "admin/desk")["interests"]["articles"]
    assert choice(env, published, True)
    assert call(env, "admin/desk")["interests"]["articles"][0]["count"] == 1
    clock.at = MORNING + timedelta(days=16)
    for value in (None, False):
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            choice(env, published, value)
    assert "interests" not in call(env, "admin/desk")


def test_roles_and_strict_requests(env, published):
    store, _ = env
    path = "v1/news/" + published["entry_id"] + "/interest"
    version = published["entry_version"]
    query = "entry_version=" + version
    body = dict(entry_version=version, interested=True)
    store.commit(dict(pk=trial.CONFIG, sk=trial._id(TWO)))
    for user, groups in (
        ("owner", "[readers]"),
        (TWO, "[readers]"),
        (ONE, "[]"),
        ("", "[readers]"),
    ):
        for payload in (None, body):
            with pytest.raises(ApiError) as exc:
                call(env, path, payload, user=user, groups=groups, query="" if payload else query)
            assert exc.value.status == 403
    for payload in (None, body):
        with pytest.raises(ApiError) as exc:
            call(
                env,
                path.replace("v1/", "probe/"),
                payload,
                user="probe",
                query="" if payload else query,
            )
        assert exc.value.status == 403
    for payload, params in (
        (None, ""),
        (None, query + "&subject=foo"),
        (None, "entry_version=x"),
        (body, query),
        (dict(body, subject=TWO), ""),
        (dict(body, interested=1), ""),
        (dict(body, entry_version=version.upper()), ""),
        (dict(interested=False), ""),
    ):
        with pytest.raises(ApiError) as exc:
            call(env, path, payload, user=ONE, query=params)
        assert exc.value.status == 400
    with pytest.raises(ApiError) as exc:
        call(env, "admin/desk", user=ONE)
    assert exc.value.status == 403
    assert not list(store.query("OP", "INTEREST#"))
    assert not list(store.query("STATS", "INTEREST#"))


def test_duplicate_off_between_member_and_count_reads(env, published, monkeypatch):
    store, _ = env
    assert choice(env, published, True)
    read = store.get

    def get(pk, sk):
        if pk == "STATS":
            monkeypatch.setattr(store, "get", read)
            assert not choice(env, published, False)
        return read(pk, sk)

    monkeypatch.setattr(store, "get", get)
    assert not choice(env, published, False)
    (stat,) = store.query("STATS", "INTEREST#")
    assert stat["count"] == 0 and stat["revision"] == 2


def test_gateway_exhausted_conflict_and_no_leaks(env, published, monkeypatch, capsys):
    store, clock = env
    key, version = published["entry_id"], published["entry_version"]
    monkeypatch.setenv("LOGIN", "https://login.invalid")
    monkeypatch.setattr(api, "client", lambda _: store.client)
    monkeypatch.setattr(api, "Clock", lambda: clock)
    event = dict(
        rawPath=f"/api/v1/news/{key}/interest",
        requestContext=dict(
            apiId="example001",
            http=dict(method="POST"),
            authorizer=dict(
                jwt=dict(
                    claims={
                        "sub": ONE,
                        "token_use": "access",
                        "client_id": "client",
                        "iss": "issuer",
                        "scope": "openid",
                        "cognito:groups": ["readers"],
                    }
                )
            ),
        ),
        headers={"content-type": "application/json"},
        body=json.dumps(dict(entry_version=version, interested=True)),
    )
    success = api.web(event, None)
    assert success["statusCode"] == 200
    assert success["headers"]["cache-control"] == "private, no-store"
    (member,) = store.query("OP", "INTEREST#")
    (token,) = member["tokens"]

    def busy(**kwargs):
        raise Conflict

    monkeypatch.setattr(store.client, "transact_write_items", busy)
    event["body"] = json.dumps(dict(entry_version=version, interested=False))
    error = api.web(event, None)
    assert error["statusCode"] == 409
    assert json.loads(error["body"]) == dict(code="CHECK_REQUIRED")
    assert choice(env, published)
    output = repr((success, error, capsys.readouterr()))
    assert ONE not in output and token not in output and member["sk"] not in output
