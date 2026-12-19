"""Manual AWS connectivity check. No prompts, inference, redirects or event-selected URLs."""

import http.client
import json
import os
import re
import ssl
from contextlib import closing
from dataclasses import dataclass

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError


@dataclass(frozen=True)
class Target:
    secret: str
    host: str
    path: str
    field: str
    expected: str


OPENAI = Target(
    "pjt03-course-editorial/openai-api-key",
    "api.openai.com",
    "/v1/models/gpt-6-luna",
    "id",
    "gpt-6-luna",
)
GEMINI = Target(
    "pjt03-course-editorial/gemini-api-key",
    "generativelanguage.googleapis.com",
    "/v1beta/models/gemini-helium",
    "name",
    "models/gemini-helium",
)
CHECK = Target(OPENAI.secret, OPENAI.host, "/v1/models/gpt-6.2-sol", "id", "gpt-6.2-sol")
TARGETS = {"openai": OPENAI, "openai-check": CHECK, "google": GEMINI}
MAX_BYTES = 65536
REGION = "us-east-1"
FUNCTION = "pjt03-course-editorial-check"


def _key(target: Target) -> str | None:
    config = Config(
        connect_timeout=3,
        read_timeout=5,
        retries={"total_max_attempts": 1},
        ignore_configured_endpoint_urls=True,
        proxies={},
    )
    with closing(boto3.client("secretsmanager", region_name=REGION, config=config)) as client:
        item = client.get_secret_value(SecretId=target.secret, VersionStage="AWSCURRENT")
    raw = item.get("SecretString")
    if (
        item.get("Name") != target.secret
        or type(raw) is not str
        or not re.fullmatch(r"[A-Za-z0-9_.-]{24,512}", raw)
        or raw.startswith("sk-") != (target in (OPENAI, CHECK))
    ):
        return None
    return raw


def _get(target: Target, key: str) -> dict:
    headers = {"Accept": "application/json"}
    if target in (OPENAI, CHECK):
        headers["Authorization"] = f"Bearer {key}"
    else:
        headers["x-goog-api-key"] = key
    with closing(
        http.client.HTTPSConnection(
            target.host, port=443, context=ssl.create_default_context(), timeout=8
        )
    ) as conn:
        conn.request("GET", target.path, headers=headers)
        response = conn.getresponse()
        status = response.status
        if status != 200:
            # No response body, header, failure message or redirect target leaves this process.
            return {"result": "HTTP_ERROR", "http": status}
        data = response.read(MAX_BYTES + 1)
    if len(data) <= MAX_BYTES:
        try:
            body = json.loads(data)
        except ValueError, RecursionError:
            body = None
        if isinstance(body, dict) and body.get(target.field) == target.expected:
            return {"result": "OK", "http": status}
    return {"result": "MODEL_UNVERIFIED", "http": status}


def handler(event, context) -> dict:
    """Return only predefined codes and the HTTP status. Never log the event or exception."""
    failure = "CONFIG_INVALID"
    try:
        if (
            os.environ.get("PJT03_ENV") != "course"
            or os.environ.get("PJT03_PURPOSE") != "editorial-check"
            or os.environ.get("AWS_REGION") != REGION
            or context.function_name != FUNCTION
        ):
            return {"result": failure}
        if type(event) is not dict or set(event) != {"provider"}:
            return {"result": "INVALID_EVENT"}
        provider = event["provider"]
        if type(provider) is not str or provider not in TARGETS:
            return {"result": "INVALID_EVENT"}
        target = TARGETS[provider]
        failure = "SECRET_UNAVAILABLE"
        try:
            key = _key(target)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "AccessDeniedException":
                return {"result": "SECRET_DENIED"}
            return {"result": failure}
        if key is None:
            return {"result": "SECRET_INVALID"}
        failure = "REQUEST_FAILED"
        return _get(target, key)
    except Exception:
        return {"result": failure}
