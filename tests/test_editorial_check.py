"""The deployed authorization check must never generate content or disclose credentials."""

import http.client
import json
import ssl
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from pjt03.entrypoints import editorial_check as check
from pjt03.run_control.costs import ROUTES

CTX = SimpleNamespace(function_name="pjt03-course-editorial-check")
KEY = "sk-" + "dummy" * 8


@pytest.fixture
def aws(monkeypatch):
    monkeypatch.setenv("PJT03_ENV", "course")
    monkeypatch.setenv("PJT03_PURPOSE", "editorial-check")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    secret = MagicMock()
    secret.get_secret_value.return_value = {"Name": check.OPENAI.secret, "SecretString": KEY}
    sdk = MagicMock(return_value=secret)
    conn = MagicMock()
    web = MagicMock(return_value=conn)
    response = conn.getresponse.return_value
    response.status = 200
    response.read.return_value = b'{"id":"gpt-6-luna"}'
    monkeypatch.setattr(check.boto3, "client", sdk)
    monkeypatch.setattr(http.client, "HTTPSConnection", web)
    return SimpleNamespace(secret=secret, sdk=sdk, web=web, conn=conn, response=response)


@pytest.mark.parametrize(
    ("provider", "stage", "host", "version", "field", "prefix", "auth", "key", "secret"),
    [
        ("openai-check", "check", "api.openai.com", "v1", "id", "", "Authorization", KEY, "openai"),
        ("openai", "select", "api.openai.com", "v1", "id", "", "Authorization", KEY, "openai"),
        (
            "google",
            "article",
            "generativelanguage.googleapis.com",
            "v1beta",
            "name",
            "models/",
            "x-goog-api-key",
            "G" * 39,
            "gemini",
        ),
    ],
)
def test_metadata_only(
    aws, provider, stage, host, version, field, prefix, auth, key, secret, capsys
):
    model = ROUTES[stage].model
    name = f"pjt03-course-editorial/{secret}-api-key"
    aws.secret.get_secret_value.return_value = {"Name": name, "SecretString": key}
    aws.response.read.return_value = json.dumps({field: prefix + model, "ignored": key}).encode()
    assert check.handler({"provider": provider}, CTX) == {"result": "OK", "http": 200}
    aws.sdk.assert_called_once()
    assert aws.sdk.call_args.args == ("secretsmanager",)
    assert aws.sdk.call_args.kwargs["region_name"] == "us-east-1"
    assert aws.sdk.call_args.kwargs["config"].retries == {"total_max_attempts": 1}
    aws.secret.get_secret_value.assert_called_once_with(SecretId=name, VersionStage="AWSCURRENT")
    aws.secret.close.assert_called_once()
    aws.web.assert_called_once()
    assert aws.web.call_args.args == (host,)
    args = aws.web.call_args.kwargs
    assert args["port"] == 443 and args["context"].verify_mode == ssl.CERT_REQUIRED
    assert args["context"].check_hostname and 0 < args["timeout"] < 30
    value = "Bearer " + key if provider.startswith("openai") else key
    aws.conn.request.assert_called_once_with(
        "GET", f"/{version}/models/{model}", headers={"Accept": "application/json", auth: value}
    )
    aws.conn.close.assert_called_once()
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize(
    "event",
    [
        None,
        [],
        {},
        {"provider": []},
        {"provider": "gemini"},
        {"provider": "openai", "url": "https://example.invalid"},
        {"provider": "google", "prompt": "ignored"},
        {"provider": "openai", "secret": KEY},
    ],
)
def test_reject_extra_data_or_unknown_providers(aws, event):
    assert check.handler(event, CTX) == {"result": "INVALID_EVENT"}
    aws.sdk.assert_not_called()
    aws.web.assert_not_called()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("PJT03_ENV", "local"),
        ("PJT03_PURPOSE", "observe"),
        ("AWS_REGION", "eu-west-1"),
    ],
)
def test_wrong_environment(aws, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    assert check.handler({"provider": "google"}, CTX) == {"result": "CONFIG_INVALID"}
    aws.sdk.assert_not_called()


def test_wrong_function(aws):
    ctx = SimpleNamespace(function_name="pjt03-course-observe-collect")
    assert check.handler({"provider": "openai"}, ctx) == {"result": "CONFIG_INVALID"}
    aws.sdk.assert_not_called()


@pytest.mark.parametrize("value", [None, "", "x", KEY + "\n", '{"key":"' + KEY + '"}', "G" * 39])
def test_bad_credentials_never_sent(aws, value):
    aws.secret.get_secret_value.return_value["SecretString"] = value
    assert check.handler({"provider": "openai"}, CTX) == {"result": "SECRET_INVALID"}
    aws.web.assert_not_called()


def test_mismatched_source_rejected(aws):
    aws.secret.get_secret_value.return_value["Name"] = check.GEMINI.secret
    assert check.handler({"provider": "openai"}, CTX) == {"result": "SECRET_INVALID"}
    aws.web.assert_not_called()


@pytest.mark.parametrize("status", [301, 307, 401, 403, 404, 429, 500])
def test_no_redirect_retry_or_error_body(aws, status):
    aws.response.status = status
    assert check.handler({"provider": "openai"}, CTX) == {"result": "HTTP_ERROR", "http": status}
    aws.conn.request.assert_called_once()
    aws.response.read.assert_not_called()
    aws.conn.close.assert_called_once()


@pytest.mark.parametrize(
    "raw",
    [
        b"not JSON",
        b'["models"]',
        b'{"id":"other"}',
        b'{"id":"gpt-6-luna"}' + b" " * check.MAX_BYTES,
    ],
)
def test_require_exact_model(aws, raw):
    aws.response.read.return_value = raw
    assert check.handler({"provider": "openai"}, CTX) == {"result": "MODEL_UNVERIFIED", "http": 200}
    aws.response.read.assert_called_once_with(check.MAX_BYTES + 1)


def test_secret_and_http_failures_redacted(aws, capsys, caplog):
    get = aws.secret.get_secret_value
    get.side_effect = ClientError(
        {"Error": {"Code": "AccessDeniedException", "Message": KEY}}, "GetSecretValue"
    )
    event = {"provider": "openai"}
    assert check.handler(event, CTX) == {"result": "SECRET_DENIED"}
    get.side_effect = RuntimeError(KEY)
    assert check.handler(event, CTX) == {"result": "SECRET_UNAVAILABLE"}
    aws.web.assert_not_called()
    get.side_effect = None
    aws.conn.request.side_effect = TimeoutError(KEY)
    assert check.handler(event, CTX) == {"result": "REQUEST_FAILED"}
    aws.conn.request.assert_called_once()
    aws.conn.close.assert_called_once()
    assert capsys.readouterr() == ("", "")
    assert KEY not in caplog.text
