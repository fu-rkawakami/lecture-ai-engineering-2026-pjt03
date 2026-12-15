"""Fictional days only. No credentials, users, external feeds or models."""

import json
from datetime import date, timedelta

import pytest
from moto import mock_aws

from pjt03.adapters.dynamo import test_client as client
from pjt03.common.clock import FixtureClock
from pjt03.entrypoints.journal import NAME, STOP, run
from pjt03.entrypoints.journal_web import api, handler
from pjt03.reader.contract import ApiError


def test_owner_only(monkeypatch):
    for k in ("LOGIN", "ISSUER", "CLIENT_ID", "OWNER_SUB", "API_ID"):
        monkeypatch.setenv(k, k.lower())
    ctx = dict(apiId="api_id", http=dict(method="GET"))
    event = dict(requestContext=ctx, rawPath="/api/v1/news")
    assert handler(event, None)["statusCode"] == 403
    claims = dict(
        token_use="access", client_id="client_id", iss="issuer", scope="openid", sub="other"
    )
    ctx["authorizer"] = dict(jwt=dict(claims=claims))
    assert handler(event, None)["statusCode"] == 403
    claims.update(sub="owner_sub", token_use="id")
    assert handler(event, None)["statusCode"] == 403


def test_owner_cycle_and_answer():
    with mock_aws():
        c = client()
        c.create_table(
            TableName=NAME,
            KeySchema=[
                dict(AttributeName="pk", KeyType="HASH"),
                dict(AttributeName="sk", KeyType="RANGE"),
            ],
            AttributeDefinitions=[dict(AttributeName=k, AttributeType="S") for k in ("pk", "sk")],
            BillingMode="PAY_PER_REQUEST",
        )
        clock = FixtureClock(STOP - timedelta(days=2))
        day = date(2026, 12, 16)
        assert run(c, day, "publish")["state"] == "NOT_READY"
        for _ in range(2):
            assert run(c, day, "prepare")["state"] == "READY"
        with pytest.raises(ApiError):
            api(c, clock, "/api/v1/news", "GET", {})
        for _ in range(2):
            assert run(c, day, "publish") == dict(state="PUBLISHED", count=4)
        cards = api(c, clock, "/api/v1/news", "GET", {})["items"]
        assert len(cards) == 4
        filtered = api(
            c,
            clock,
            "/api/v1/news",
            "GET",
            dict(rawQueryString="lecture_no=" + str(cards[0]["primary"])),
        )
        assert cards[0] in filtered["items"]
        with pytest.raises(ValueError):
            api(c, clock, "/api/v1/news", "GET", dict(rawQueryString="lecture_no=00"))
        key = cards[0]["entry_id"]
        detail = api(c, clock, "/api/v1/news/" + key, "GET", {})
        assert "solution" not in detail and "claims" not in detail
        path = "/api/v1/practice/" + detail["question"]["question_id"] + "/answers"
        event = dict(
            body=json.dumps(
                dict(
                    entry_id=key,
                    entry_version=detail["article"]["entry_version"],
                    operation_id=detail["operation"]["operation_id"],
                    question_version=detail["question"]["question_version"],
                    choice=0,
                    reason=1,
                )
            )
        )
        assert "solution" in api(c, clock, path, "POST", event)
        with pytest.raises(ApiError) as error:
            api(c, clock, path, "POST", event)
        assert error.value.status == 409
