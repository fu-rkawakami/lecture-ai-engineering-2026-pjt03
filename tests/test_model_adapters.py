"""Fake HTTP & Bedrock transport and strict decoding tests for model adapters."""

import http.client
import json
import ssl
from dataclasses import FrozenInstanceError, fields
from datetime import datetime
from types import SimpleNamespace

import boto3
import pytest
from botocore.exceptions import ClientError, ReadTimeoutError

import pjt03.adapters.models as models
from pjt03.adapters.models import (
    BEDROCK_REGION,
    MAX_REPLY_BYTES,
    NOVA_MODEL,
    WireReply,
    bedrock_runtime_client,
    decode_reply,
    send_once,
)
from pjt03.common.config import ConfigError
from pjt03.editorial.response import parse_response
from pjt03.editorial.selection import ROOT, Hold
from pjt03.entrypoints import model_probe as cli
from pjt03.run_control.costs import HELIUM, HYDROGEN, NOVA_LITE, ROUTES, Route, Usage

OPENAI_SELECT = ROUTES["select"]
OPENAI_CHECK = ROUTES["check"]
NOVA = NOVA_LITE
SYNTHETIC_DATA = b'{"source_data":{"version":"v1","title":"Synthetic","facts":["f0"]}}'


class FakeResponse:
    def __init__(
        self,
        status: int,
        payload: bytes | dict,
        headers: dict[str, str] | None = None,
        *,
        length: int = 0,
    ):
        self.status = status
        self._payload = (
            json.dumps(payload, ensure_ascii=False).encode("utf-8")
            if isinstance(payload, dict)
            else payload
        )
        self._headers = headers or {}
        self.length = length
        self.closed = False

    def getheader(self, name: str):
        return next((v for k, v in self._headers.items() if k.lower() == name.lower()), None)

    def read(self, amt: int = -1) -> bytes:
        return self._payload if amt < 0 else self._payload[:amt]

    def close(self) -> None:
        self.closed = True


class FakeHTTP:
    def __init__(self, outcome):
        self.outcome = outcome
        self.calls: list[dict] = []

    def __call__(self, host: str, *, port: int, timeout: int, context: ssl.SSLContext):
        record = {
            "host": host,
            "port": port,
            "timeout": timeout,
            "context": context,
            "closed": False,
        }
        self.calls.append(record)
        outcome = self.outcome

        class Conn:
            sock = None

            def connect(self):
                record["connected"] = True

            def request(self, method: str, path: str, *, body: bytes, headers: dict[str, str]):
                record.update(method=method, path=path, body=body, headers=dict(headers))
                if isinstance(outcome, BaseException):
                    raise outcome

            def getresponse(self):
                if isinstance(outcome, BaseException):
                    raise outcome
                return outcome

            def close(self):
                record["closed"] = True

        return Conn()


def openai_ok(
    text: str = '{"ok":true}',
    *,
    model: str = "gpt-6-luna",
    status: str = "completed",
    output=None,
    usage=None,
    **extra,
) -> dict:
    return {
        "id": "resp_synthetic",
        "object": "response",
        "model": model,
        "status": status,
        "error": None,
        "incomplete_details": None,
        "output": (
            [
                {"type": "reasoning", "status": "completed", "summary": []},
                {
                    "type": "message",
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": text, "annotations": []}],
                },
            ]
            if output is None
            else output
        ),
        "usage": (
            {
                "input_tokens": 20,
                "input_tokens_details": {"cached_tokens": 0},
                "output_tokens": 20,
                "output_tokens_details": {"reasoning_tokens": 10},
                "total_tokens": 40,
            }
            if usage is None
            else usage
        ),
        **extra,
    }


def gemini_ok(
    text: str = '{"ok":true}',
    *,
    model: str = "gemini-helium",
    status: str = "completed",
    outputs=None,
    usage=None,
    **extra,
) -> dict:
    return {
        "id": "int_synthetic",
        "model": model,
        "status": status,
        "steps": [
            {"type": "thought", "signature": "sig"},
            {
                "type": "model_output",
                "content": [{"type": "text", "text": text}] if outputs is None else outputs,
            },
        ],
        "usage": (
            {
                "total_input_tokens": 20,
                "total_output_tokens": 10,
                "total_thought_tokens": 10,
                "total_cached_tokens": 0,
                "total_tokens": 40,
            }
            if usage is None
            else usage
        ),
        **extra,
    }


def bedrock_ok(
    text: str = '{"ok":true}', *, stop: str = "end_turn", output=None, usage=None, **extra
) -> dict:
    return {
        "output": (
            {"message": {"role": "assistant", "content": [{"text": text}]}}
            if output is None
            else output
        ),
        "stopReason": stop,
        "usage": {"inputTokens": 20, "outputTokens": 10, "totalTokens": 30}
        if usage is None
        else usage,
        "ResponseMetadata": {"HTTPStatusCode": 200, "HTTPHeaders": {"x-amzn-requestid": "req-1"}},
        **extra,
    }


def test_wire_reply_frozen_and_safe_repr():
    reply = WireReply(429, {"secret_body": "nope"}, "untrusted_code_xyz", "60-untrusted")
    assert fields(WireReply)[1].name == "body" and fields(WireReply)[1].repr is False
    assert WireReply(0, {}) == WireReply(0, {}, "", "")
    rendered = repr(reply)
    assert rendered == "WireReply(status=429)"
    for token in ("secret_body", "nope", "untrusted_code_xyz", "60-untrusted"):
        assert token not in rendered
    with pytest.raises(FrozenInstanceError):
        reply.status = 200


@pytest.mark.parametrize(
    "bad_route",
    [
        Route("openai", "gpt-6-luna", "medium", 100, 500),
        Route("openai", "gpt-6.2-sol", "low", 2000, 10000),
        Route("openai", "gpt-4o", "low", 100, 500),
        Route("google", "gemini-4-neon", "low", 3000, 15000),
        Route("google", "gemini-helium", "none", 1500, 7500),
        Route("google", "gemini-helium", "low", 1500, 7500),
        Route("openai", "gpt-6-luna", "low", 100, 500),
        Route("openai", "gpt-6.2-sol", "medium", 2000, 10000),
        Route("bedrock", NOVA_MODEL, "low", 0, 0),
        Route("bedrock", NOVA_MODEL, "none", 0, 0),
        Route("bedrock", "amazon.nova-pro-v1:0", "none", 0, 0),
        Route("anthropic", "claude-x", "low", 1, 1),
        "not-a-route",
    ],
)
def test_route_whitelist_strict(bad_route):
    with pytest.raises(ConfigError, match="ROUTE_DENIED"):
        send_once(bad_route, "Return JSON.", SYNTHETIC_DATA, 64, api_key="k")
    with pytest.raises(ConfigError, match="ROUTE_DENIED"):
        decode_reply(bad_route, WireReply(200, {}))


def test_explicit_credentials_no_env_and_no_exception_leakage(monkeypatch):
    for var in (
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
    ):
        monkeypatch.setenv(var, "ambient-secret-value")
    with pytest.raises(ConfigError):
        send_once(OPENAI_SELECT, "Return JSON.", SYNTHETIC_DATA, 64)
    with pytest.raises(ConfigError):
        send_once(HELIUM, "Return JSON.", SYNTHETIC_DATA, 64)
    with pytest.raises(ConfigError):
        send_once(NOVA, "Return JSON.", SYNTHETIC_DATA, 64)

    secret_key = "sk-secret\r\nInjected: 1"
    with pytest.raises(ConfigError) as exc_key:
        send_once(OPENAI_SELECT, "Return JSON.", SYNTHETIC_DATA, 64, api_key=secret_key)
    assert "sk-secret" not in str(exc_key.value) and "Injected" not in repr(exc_key.value)

    with pytest.raises(ConfigError) as exc_data:
        send_once(OPENAI_SELECT, "Return JSON.", b"\xffsecret-bytes", 64, api_key="test-key")
    assert "secret-bytes" not in repr(exc_data.value)

    with pytest.raises(ConfigError) as exc_inst:
        send_once(OPENAI_SELECT, "secret\ud800", SYNTHETIC_DATA, 64, api_key="test-key")
    assert "secret" not in repr(exc_inst.value)

    for bad_max in (0, -5, True):
        with pytest.raises(ConfigError):
            send_once(OPENAI_SELECT, "Return JSON.", SYNTHETIC_DATA, bad_max, api_key="test-key")

    fake_bedrock = SimpleNamespace(converse=lambda **kw: bedrock_ok())
    with pytest.raises(ConfigError):
        send_once(
            OPENAI_SELECT,
            "Return JSON.",
            SYNTHETIC_DATA,
            64,
            api_key="k",
            bedrock_client=fake_bedrock,
        )
    with pytest.raises(ConfigError):
        send_once(
            NOVA, "Return JSON.", SYNTHETIC_DATA, 64, api_key="k", bedrock_client=fake_bedrock
        )

    wrong_region = SimpleNamespace(
        converse=lambda **kw: bedrock_ok(),
        meta=SimpleNamespace(
            region_name="ap-northeast-1",
            service_model=SimpleNamespace(service_name="bedrock-runtime"),
        ),
    )
    with pytest.raises(ConfigError, match="ROUTE_DENIED"):
        send_once(NOVA, "Return JSON.", SYNTHETIC_DATA, 64, bedrock_client=wrong_region)


def test_bedrock_factory_pinned_config_without_default_creds(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-northeast-1")
    monkeypatch.setenv("AWS_ENDPOINT_URL", "https://evil.invalid")
    monkeypatch.setenv("AWS_ENDPOINT_URL_BEDROCK_RUNTIME", "https://evil.invalid")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:8080")
    session = boto3.session.Session(
        aws_access_key_id="fixture", aws_secret_access_key="fixture", region_name="ap-northeast-1"
    )
    client = bedrock_runtime_client(session)
    assert client.meta.region_name == BEDROCK_REGION == "us-east-1"
    assert client.meta.service_model.service_name == "bedrock-runtime"
    assert client.meta.endpoint_url == "https://bedrock-runtime.us-east-1.amazonaws.com"
    assert client.meta.config.retries["total_max_attempts"] == 1
    assert client.meta.config.proxies == {}
    assert models.BEDROCK_CONFIG.ignore_configured_endpoint_urls is True
    client.close()


@pytest.mark.parametrize(("route", "effort"), [(OPENAI_SELECT, "high"), (OPENAI_CHECK, "high")])
def test_openai_responses_request_and_decode(route, effort):
    fake = FakeHTTP(FakeResponse(200, openai_ok('{"a":1}', model=f"{route.model}-2026-12-01")))
    reply = send_once(
        route,
        "System JSON.",
        SYNTHETIC_DATA,
        256,
        api_key="test-openai-key",
        connection_factory=fake,
    )
    assert reply.status == 200 and len(fake.calls) == 1
    call = fake.calls[0]
    assert (call["host"], call["port"], call["method"], call["path"]) == (
        "api.openai.com",
        443,
        "POST",
        "/v1/responses",
    )
    assert isinstance(call["context"], ssl.SSLContext) and call["closed"] is True
    assert call["headers"]["Authorization"] == "Bearer test-openai-key"
    assert call["headers"]["Accept-Encoding"] == "identity"
    sent = json.loads(call["body"])
    assert sent == {
        "model": route.model,
        "input": [
            {"role": "developer", "content": "System JSON."},
            {"role": "user", "content": SYNTHETIC_DATA.decode()},
        ],
        "reasoning": {"effort": effort},
        "text": {"format": models.response_format(route)},
        "max_output_tokens": 256,
        "store": False,
        "prompt_cache_options": {"mode": "explicit"},
    }
    fmt = sent["text"]["format"]
    assert fmt["type"] == "json_schema" and fmt["strict"] is True
    schema = fmt["schema"]
    sample = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_bytes())[0]["responses"]
    stage = "select" if route == OPENAI_SELECT else "check"
    assert set(schema["required"]) == set(sample[stage]) == set(schema["properties"])
    assert schema["additionalProperties"] is False
    if stage == "check":
        claim = schema["properties"]["claims"]["items"]
        assert set(claim["required"]) == set(sample[stage]["claims"][0])
        assert claim["additionalProperties"] is False
    assert "tools" not in sent and "previous_response_id" not in sent
    text, usage = decode_reply(route, reply)
    assert text == '{"a":1}' and parse_response(text, "select") == {"a": 1}
    assert usage == Usage(20, 10, 10, 0, 0) and usage.outputs == 20


@pytest.mark.parametrize("route,level", [(HELIUM, "high"), (HYDROGEN, "low")])
def test_gemini_interactions_request_and_decode(route, level, monkeypatch):
    fenced = '```json\n{"a":1}\n```'
    fake = FakeHTTP(FakeResponse(200, gemini_ok(fenced, model=f"models/{route.model}")))
    monkeypatch.setattr(models, "HTTPSConnection", fake)
    reply = send_once(route, "System JSON.", SYNTHETIC_DATA, 512, api_key="test-google-key")
    assert reply.status == 200 and len(fake.calls) == 1
    call = fake.calls[0]
    assert (call["host"], call["port"], call["method"], call["path"]) == (
        "generativelanguage.googleapis.com",
        443,
        "POST",
        "/v1beta/interactions",
    )
    assert call["headers"]["x-goog-api-key"] == "test-google-key"
    assert call["headers"]["Api-Revision"] == "2026-05-20"
    assert "test-google-key" not in call["path"]
    sent = json.loads(call["body"])
    assert sent == {
        "model": route.model,
        "input": SYNTHETIC_DATA.decode(),
        "system_instruction": "System JSON.",
        "response_format": {"type": "text", "mime_type": "application/json"},
        "store": False,
        "cache_control": {"mode": "off"},
        "generation_config": {"thinking_level": level, "max_output_tokens": 512},
    }
    assert "tools" not in sent and "previous_interaction_id" not in sent
    text, usage = decode_reply(route, reply)
    assert text == fenced and parse_response(text, "article") == {"a": 1}
    assert usage == Usage(20, 10, 10, 0, 0) and usage.outputs == 20


@pytest.mark.parametrize(
    ("route", "status", "payload", "headers", "expected_code", "expected_ra"),
    [
        (
            OPENAI_SELECT,
            429,
            {"error": {"code": "rate_limit_exceeded", "message": "secret quota detail"}},
            {"Retry-After": "12"},
            "rate_limit_exceeded",
            "12",
        ),
        (
            OPENAI_SELECT,
            500,
            {"error": {"code": None, "type": "server_error", "message": "secret trace"}},
            {},
            "server_error",
            "",
        ),
        (
            OPENAI_SELECT,
            401,
            {"error": {"code": "Invalid key sk-secret in message", "message": "secret"}},
            {},
            "",
            "",
        ),
        (
            HELIUM,
            429,
            {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "secret quota"}},
            {"retry-after": "30"},
            "RESOURCE_EXHAUSTED",
            "30",
        ),
        (
            HELIUM,
            403,
            {"error": {"code": 403, "details": [{"reason": "API_KEY_INVALID"}], "message": "s"}},
            {},
            "API_KEY_INVALID",
            "",
        ),
        (OPENAI_SELECT, 302, b"redirect", {"Location": "https://other.invalid/x"}, "", ""),
        (HELIUM, 502, b"<html>bad gateway</html>", {}, "", ""),
    ],
)
def test_http_rejections_return_status_and_code_only_no_redirects_or_retries(
    route, status, payload, headers, expected_code, expected_ra
):
    fake = FakeHTTP(FakeResponse(status, payload, headers))
    reply = send_once(
        route, "Return JSON.", SYNTHETIC_DATA, 64, api_key="k", connection_factory=fake
    )
    assert len(fake.calls) == 1
    assert reply == WireReply(status, {}, expected_code, expected_ra)
    assert reply.body == {}
    assert decode_reply(route, reply) == (None, None)


@pytest.mark.parametrize(
    ("code", "param", "category", "field"),
    [
        ("invalid_value", "input", "invalid_value", "input"),
        ("unsupported_parameter", "text.format", "unsupported_parameter", "text.format"),
        (None, "private.key", "invalid_request_error", "UNKNOWN"),
        ("private_code", ["private"], "UNCLASSIFIED", "UNKNOWN"),
    ],
)
def test_only_fixed_request_diagnostics_survive(code, param, category, field):
    payload = {
        "error": dict(type="invalid_request_error", code=code, param=param, message="private_body")
    }
    fake = FakeHTTP(FakeResponse(400, payload))
    reply = send_once(
        OPENAI_SELECT, "Return JSON.", SYNTHETIC_DATA, 64, api_key="k", connection_factory=fake
    )
    assert reply.bad_request() == dict(category=category, parameter=field)
    assert reply.body == {} and "private" not in repr(reply)
    assert len(fake.calls) == 1
    assert WireReply(429, {}, code or "").bad_request() is None


@pytest.mark.parametrize(
    "outcome",
    [
        TimeoutError("secret timeout"),
        ConnectionResetError("secret reset"),
        ssl.SSLCertVerificationError("bad cert"),
        http.client.RemoteDisconnected("closed"),
        FakeResponse(200, b"not-json"),
        FakeResponse(200, b"[]"),
        FakeResponse(200, b'{"a":1,"a":2}'),
        FakeResponse(200, b'{"a":NaN}'),
        FakeResponse(200, b"x" * (MAX_REPLY_BYTES + 1)),
        FakeResponse(200, b'{"status":"completed"}', length=10),
    ],
)
def test_http_ambiguous_failures_return_zero_reply(outcome):
    fake = FakeHTTP(outcome)
    reply = send_once(
        OPENAI_SELECT, "Return JSON.", SYNTHETIC_DATA, 64, api_key="k", connection_factory=fake
    )
    assert reply == WireReply(0, {})
    assert len(fake.calls) == 1
    assert decode_reply(OPENAI_SELECT, reply) == (None, None)


def test_bedrock_converse_transport_rejections_and_ambiguous_failures():
    seen: list[dict] = []

    class FakeBedrock:
        meta = SimpleNamespace(
            region_name="us-east-1",
            service_model=SimpleNamespace(service_name="bedrock-runtime"),
        )

        def __init__(self, outcome):
            self.outcome = outcome

        def converse(self, **kwargs):
            seen.append(kwargs)
            if isinstance(self.outcome, BaseException):
                raise self.outcome
            return self.outcome

    reply = send_once(
        NOVA, "Return JSON.", SYNTHETIC_DATA, 128, bedrock_client=FakeBedrock(bedrock_ok())
    )
    assert reply.status == 200 and "ResponseMetadata" not in reply.body
    assert seen == [
        {
            "modelId": NOVA_MODEL,
            "system": [{"text": "Return JSON."}],
            "messages": [{"role": "user", "content": [{"text": SYNTHETIC_DATA.decode()}]}],
            "inferenceConfig": {"maxTokens": 128},
        }
    ]
    assert decode_reply(NOVA, reply) == ('{"ok":true}', Usage(20, 10, 0, 0, 0))

    err = ClientError(
        {
            "Error": {"Code": "ThrottlingException", "Message": "secret account limit"},
            "ResponseMetadata": {"HTTPStatusCode": 429, "HTTPHeaders": {"retry-after": "7"}},
        },
        "Converse",
    )
    rejected = send_once(NOVA, "Return JSON.", SYNTHETIC_DATA, 64, bedrock_client=FakeBedrock(err))
    assert rejected == WireReply(429, {}, "ThrottlingException", "7") and rejected.body == {}
    assert "secret" not in repr(rejected) and decode_reply(NOVA, rejected) == (None, None)

    ambiguous_err = ClientError({"Error": {"Code": "Unknown"}}, "Converse")
    assert send_once(
        NOVA, "Return JSON.", SYNTHETIC_DATA, 64, bedrock_client=FakeBedrock(ambiguous_err)
    ) == WireReply(0, {})
    timeout = ReadTimeoutError(endpoint_url="https://bedrock-runtime.us-east-1.amazonaws.com")
    assert send_once(
        NOVA, "Return JSON.", SYNTHETIC_DATA, 64, bedrock_client=FakeBedrock(timeout)
    ) == WireReply(0, {})


@pytest.mark.parametrize(
    ("route", "body"),
    [
        (
            OPENAI_SELECT,
            openai_ok(status="incomplete", incomplete_details={"reason": "max_output_tokens"}),
        ),
        (OPENAI_SELECT, openai_ok(status="failed", error={"code": "server_error"})),
        (
            OPENAI_SELECT,
            openai_ok(
                output=[
                    {
                        "type": "message",
                        "role": "assistant",
                        "status": "completed",
                        "content": [{"type": "refusal", "refusal": "cannot"}],
                    }
                ]
            ),
        ),
        (
            OPENAI_SELECT,
            openai_ok(output=[{"type": "function_call", "name": "f", "arguments": "{}"}]),
        ),
        (
            OPENAI_SELECT,
            openai_ok(
                output=[
                    {"type": "web_search_call"},
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": '{"a":1}'}],
                    },
                ]
            ),
        ),
        (
            OPENAI_SELECT,
            openai_ok(
                output=[
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [
                            {
                                "type": "output_text",
                                "text": '{"a":1}',
                                "annotations": [{"type": "url_citation"}],
                            }
                        ],
                    }
                ]
            ),
        ),
        (
            OPENAI_SELECT,
            openai_ok(
                output=[
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": '{"a":1}'}],
                    },
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": '{"b":2}'}],
                    },
                ]
            ),
        ),
        (OPENAI_SELECT, openai_ok(text="   ")),
        (HELIUM, gemini_ok(status="incomplete")),
        (HELIUM, gemini_ok(status="failed", error={"message": "blocked"})),
        (HELIUM, gemini_ok(finish_reason="SAFETY")),
        (HELIUM, gemini_ok(block_reason="SAFETY")),
        (
            HELIUM,
            gemini_ok(
                steps=[
                    {"type": "function_call"},
                    {"type": "model_output", "content": [{"type": "text", "text": "{}"}]},
                ]
            ),
        ),
        (HELIUM, gemini_ok(steps=[])),
        (HELIUM, gemini_ok(outputs=[{"type": "function_call", "name": "f"}])),
        (
            HELIUM,
            gemini_ok(
                outputs=[{"type": "google_search_call"}, {"type": "text", "text": '{"a":1}'}]
            ),
        ),
        (
            HELIUM,
            gemini_ok(outputs=[{"type": "text", "text": '{"a":1}', "annotations": [{"url": "u"}]}]),
        ),
        (
            HELIUM,
            gemini_ok(
                outputs=[{"type": "text", "text": '{"a":1}'}, {"type": "text", "text": '{"b":2}'}]
            ),
        ),
        (HELIUM, gemini_ok(outputs=[{"type": "thought", "signature": "sig"}])),
        (NOVA, bedrock_ok(stop="max_tokens")),
        (NOVA, bedrock_ok(stop="content_filtered")),
        (NOVA, bedrock_ok(stop="guardrail_intervened")),
        (
            NOVA,
            bedrock_ok(
                stop="tool_use",
                output={"message": {"role": "assistant", "content": [{"toolUse": {}}]}},
            ),
        ),
        (
            NOVA,
            bedrock_ok(
                output={"message": {"role": "assistant", "content": [{"text": "a"}, {"text": "b"}]}}
            ),
        ),
        (NOVA, bedrock_ok(text="\n  ")),
    ],
)
def test_invalid_partial_blocked_outputs_preserve_known_usage(route, body):
    text, usage = decode_reply(route, WireReply(200, body))
    assert text is None
    expected = Usage(20, 10, 0, 0, 0) if route.provider == "bedrock" else Usage(20, 10, 10, 0, 0)
    assert usage == expected


@pytest.mark.parametrize(
    ("route", "body"),
    [
        (OPENAI_SELECT, openai_ok(model="gpt-6.2-sol")),
        (OPENAI_SELECT, openai_ok(model="gpt-6-luna-mini")),
        (OPENAI_SELECT, openai_ok(model="gpt-6-luna-2026-99-99")),
        (OPENAI_SELECT, openai_ok(model=None)),
        (HELIUM, gemini_ok(model="gemini-4-hydrogen")),
        (HELIUM, gemini_ok(model="models/gemini-4-hydrogen")),
        (NOVA, bedrock_ok(modelId="amazon.nova-pro-v1:0")),
    ],
)
def test_model_mismatch_rejects_text_and_usage(route, body):
    assert decode_reply(route, WireReply(200, body)) == (None, None)


def test_usage_precision_optional_zeros_and_malformed_rejection():
    # OpenAI cache read/write preserved, missing/malformed required fields -> None.
    _, u = decode_reply(
        OPENAI_SELECT,
        WireReply(
            200,
            openai_ok(
                usage={
                    "input_tokens": 50,
                    "input_tokens_details": {"cached_tokens": 12, "cache_write_tokens": 5},
                    "output_tokens": 30,
                    "output_tokens_details": {"reasoning_tokens": 18},
                    "total_tokens": 80,
                }
            ),
        ),
    )
    assert u == Usage(50, 12, 18, 12, 5)
    for bad_usage in (
        {},
        {"input_tokens": 20, "output_tokens": 10},
        {
            "input_tokens": 20,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens": 10,
            "output_tokens_details": {"reasoning_tokens": 11},
        },
        {
            "input_tokens": 20,
            "input_tokens_details": {"cached_tokens": 21},
            "output_tokens": 10,
            "output_tokens_details": {"reasoning_tokens": 0},
        },
        {
            "input_tokens": True,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens": 10,
            "output_tokens_details": {"reasoning_tokens": 0},
        },
    ):
        text, usage = decode_reply(OPENAI_SELECT, WireReply(200, openai_ok(usage=bad_usage)))
        assert text == '{"ok":true}' and usage is None

    # Gemini: proto3 omitted cached defaults to 0; omitted thought/output inferred only if proved.
    _, u_g1 = decode_reply(
        HELIUM,
        WireReply(
            200,
            gemini_ok(
                usage={"total_input_tokens": 30, "total_output_tokens": 15, "total_tokens": 45}
            ),
        ),
    )
    assert u_g1 == Usage(30, 15, 0, 0, 0)
    _, u_g2 = decode_reply(
        HELIUM,
        WireReply(
            200,
            gemini_ok(
                status="incomplete",
                usage={"total_input_tokens": 30, "total_thought_tokens": 10, "total_tokens": 40},
            ),
        ),
    )
    assert u_g2 == Usage(30, 0, 10, 0, 0)
    _, u_g3 = decode_reply(
        HELIUM,
        WireReply(
            200,
            gemini_ok(
                usage={
                    "total_input_tokens": 50,
                    "total_output_tokens": 10,
                    "total_thought_tokens": 5,
                    "total_cached_tokens": 20,
                    "total_cache_write_tokens": 8,
                    "total_tokens": 65,
                }
            ),
        ),
    )
    assert u_g3 == Usage(50, 10, 5, 20, 8)
    for bad_usage in (
        {"total_input_tokens": 30, "total_output_tokens": 15},
        {"total_input_tokens": 30, "total_output_tokens": 15, "total_tokens": 50},
        {
            "total_input_tokens": 30,
            "total_output_tokens": 15,
            "total_thought_tokens": None,
            "total_tokens": 45,
        },
        {
            "total_input_tokens": 30,
            "total_output_tokens": 15,
            "total_thought_tokens": 5,
            "total_tool_use_tokens": 4,
            "total_tokens": 54,
        },
        {
            "total_input_tokens": 30,
            "total_output_tokens": 15,
            "total_thought_tokens": 5,
            "cached_tokens_by_modality": [{"modality": "text", "tokens": 10}],
            "total_tokens": 50,
        },
    ):
        assert decode_reply(HELIUM, WireReply(200, gemini_ok(usage=bad_usage)))[1] is None

    # Bedrock: cache read/write optional; malformed required fields -> None.
    _, u_b = decode_reply(
        NOVA,
        WireReply(
            200,
            bedrock_ok(
                usage={
                    "inputTokens": 25,
                    "outputTokens": 12,
                    "cacheReadInputTokens": 40,
                    "cacheWriteInputTokens": 10,
                    "totalTokens": 37,
                }
            ),
        ),
    )
    assert u_b == Usage(25, 12, 0, 40, 10)
    for bad_usage in (
        {"inputTokens": 25},
        {"inputTokens": 25, "outputTokens": False},
        {"inputTokens": 25, "outputTokens": 12, "totalTokens": 99},
    ):
        assert decode_reply(NOVA, WireReply(200, bedrock_ok(usage=bad_usage)))[1] is None


def test_no_stripping_prose_into_json_text():
    prose = 'Here is the JSON: {"ok":true}'
    text, usage = decode_reply(OPENAI_SELECT, WireReply(200, openai_ok(prose)))
    assert text == prose and usage == Usage(20, 10, 10, 0, 0)
    with pytest.raises(Hold, match="INVALID_OUTPUT"):
        parse_response(text, "select")


@pytest.mark.parametrize(
    ("provider", "cost"), [("openai", 12), ("google", 180), ("google", None), ("bedrock", 4)]
)
def test_cli_single_request_through_transport_and_ledger(
    provider, cost, make_run, monkeypatch, capsys
):
    at = datetime(2027, 1, 14 if cost is None else 15, 18, tzinfo=cli.JST)
    run = make_run(purpose="dev", at=at)
    for k, v in {
        "PJT03_ENV": "local",
        "PJT03_PURPOSE": "dev",
        "PJT03_DDB_ENDPOINT": cli.LOCAL.endpoint,
        "PJT03_DAILY_LIMIT_MICRO_USD": "100000",
        "PJT03_FETCH_ENABLED": "false",
        "PJT03_LOCAL_OBSERVE": "false",
        "PJT03_MATERIALS_POLICY": "",
        "AWS_BEARER_TOKEN_BEDROCK": "",
        "AWS_PROFILE": "fixture",
        "GEMINI_API_KEY": "fixture-only-key",
        "OPENAI_API_KEY": "fixture-only-key",
    }.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(cli, "Clock", lambda: run.clock)
    monkeypatch.setattr(cli, "Store", lambda db, settings: run.store)
    monkeypatch.setattr(cli, "local_client", lambda endpoint: SimpleNamespace(close=lambda: None))
    fixture = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_bytes())[0]
    stage = "select" if provider == "openai" else "article"
    raw = json.dumps(fixture["responses"][stage], ensure_ascii=False)
    if provider == "bedrock":
        calls = []

        def converse(**kwargs):
            calls.append(kwargs)
            assert kwargs["inferenceConfig"] == {"maxTokens": 1024}
            return bedrock_ok(raw)

        session = SimpleNamespace(get_credentials=lambda: SimpleNamespace(method="sso"))
        monkeypatch.setattr(cli, "boto3", SimpleNamespace(Session=lambda profile_name: session))
        monkeypatch.setattr(
            cli,
            "bedrock_runtime_client",
            lambda s: SimpleNamespace(converse=converse, close=lambda: None),
        )
    else:
        body = openai_ok(raw) if provider == "openai" else gemini_ok(raw)
        transport = FakeHTTP(FakeResponse(200, body))
        calls = transport.calls
        monkeypatch.setattr(models, "HTTPSConnection", transport)
    args = ["--live", provider]
    if cost is None:
        assert cli.main(args) == 1
        assert capsys.readouterr().out.strip() == "BUDGET_BLOCKED"
        assert not calls
        assert cli.Budget(run.store, 100000, 8192, 4096).totals(at.date(), simulated=False) == (
            0,
            0,
        )
        return
    assert cli.main(args) == 0
    output = capsys.readouterr().out
    assert "fixture-only-key" not in output and "Kairo" not in output
    report = json.loads(output)
    assert not report["simulated"] and report["spent_micro_usd"] == cost
    assert report["stage"] == stage and report["status"] == "OK"
    assert cli.main(args) == 1
    assert capsys.readouterr().out.strip() == "ALREADY_SETTLED"
    assert len(calls) == 1
    day = run.clock.now().astimezone(cli.JST).date()
    assert cli.Budget(run.store, 100000, 8192, 4096).totals(day, simulated=False) == (cost, 0)


def test_explicit_stage_response_format_and_keyword_only():
    select_fmt = models.response_format(OPENAI_SELECT)
    check_fmt = models.response_format(OPENAI_CHECK)
    assert models.response_format(OPENAI_SELECT, stage=None) == select_fmt
    assert models.response_format(OPENAI_CHECK, stage=None) == check_fmt
    assert models.response_format(OPENAI_SELECT, stage="select") == select_fmt
    assert models.response_format(OPENAI_SELECT, stage="check") == check_fmt
    assert models.response_format(OPENAI_CHECK, stage="check") == check_fmt
    assert models.response_format(OPENAI_CHECK, stage="article") == {"type": "json_object"}
    assert models.response_format(OPENAI_SELECT, stage="article") == {"type": "json_object"}
    assert models.response_format(OPENAI_CHECK, stage="question") == {"type": "json_object"}

    with pytest.raises(TypeError):
        models.response_format(OPENAI_SELECT, "select")
    with pytest.raises(TypeError):
        models._http_request(OPENAI_SELECT, "Return JSON.", "{}", 64, "k", "select")
    with pytest.raises(TypeError):
        send_once(OPENAI_SELECT, "Return JSON.", SYNTHETIC_DATA, 64, "select")


@pytest.mark.parametrize(
    ("stage", "route", "json_mode"),
    [
        ("select", OPENAI_SELECT, False),
        ("check", OPENAI_SELECT, False),
        ("check", OPENAI_CHECK, False),
        ("article", OPENAI_CHECK, True),
        ("article", OPENAI_SELECT, True),
        ("question", OPENAI_CHECK, True),
    ],
)
def test_explicit_stage_openai_transport_and_json_marker(stage, route, json_mode):
    fake = FakeHTTP(FakeResponse(200, openai_ok('{"ok":true}', model=route.model)))
    reply = send_once(
        route,
        "Draft response.",
        SYNTHETIC_DATA,
        256,
        api_key="test-openai-key",
        connection_factory=fake,
        stage=stage,
    )
    assert reply.status == 200 and len(fake.calls) == 1
    sent = json.loads(fake.calls[0]["body"])
    assert sent["model"] == route.model
    assert sent["text"]["format"] == models.response_format(route, stage=stage)
    dev_prompt = sent["input"][0]["content"]
    if json_mode:
        assert "JSON" in dev_prompt and dev_prompt.lower().count("json") == 1
        assert dev_prompt.startswith("Draft response.")
        # Already marked prompts (including re-encoded prompt) do not duplicate the marker.
        for marked in (dev_prompt, "Already JSON.", "Already json."):
            _, body = models._http_request(route, marked, "{}", 256, "k", stage=stage)
            assert json.loads(body)["input"][0]["content"] == marked
    else:
        assert dev_prompt == "Draft response."


@pytest.mark.parametrize(
    ("route", "stage"),
    [
        (OPENAI_CHECK, "select"),
        (OPENAI_SELECT, "question"),
        (OPENAI_SELECT, "unknown"),
        (OPENAI_CHECK, ""),
        (OPENAI_SELECT, 123),
        (OPENAI_SELECT, []),
        (HELIUM, "article"),
        (HELIUM, "select"),
        (HYDROGEN, "check"),
        (NOVA, "article"),
        (NOVA, "question"),
    ],
)
def test_explicit_stage_rejects_disallowed_combinations_before_transport(route, stage):
    with pytest.raises(ConfigError, match="ROUTE_DENIED"):
        models.response_format(route, stage=stage)
    with pytest.raises(ConfigError, match="ROUTE_DENIED"):
        models._http_request(route, "Return JSON.", "{}", 64, "k", stage=stage)

    if route.provider == "bedrock":
        calls: list[dict] = []
        fake_bedrock = SimpleNamespace(
            converse=lambda **kw: calls.append(kw) or bedrock_ok(),
            meta=SimpleNamespace(
                region_name=BEDROCK_REGION,
                service_model=SimpleNamespace(service_name="bedrock-runtime"),
            ),
        )
        with pytest.raises(ConfigError, match="ROUTE_DENIED"):
            send_once(
                route,
                "Return JSON.",
                SYNTHETIC_DATA,
                64,
                bedrock_client=fake_bedrock,
                stage=stage,
            )
        assert calls == []
    else:
        fake = FakeHTTP(FakeResponse(200, openai_ok()))
        with pytest.raises(ConfigError, match="ROUTE_DENIED"):
            send_once(
                route,
                "Return JSON.",
                SYNTHETIC_DATA,
                64,
                api_key="k",
                connection_factory=fake,
                stage=stage,
            )
        assert fake.calls == []
