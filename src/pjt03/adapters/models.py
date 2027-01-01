"""Opt-in single-request model wire transports and strict envelope decoders."""

import http.client
import json
import re
import socket
import ssl
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date
from http.client import HTTPException
from threading import Thread, Timer
from time import monotonic
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from pjt03.common.config import ConfigError
from pjt03.run_control.costs import HYDROGEN, LUNA, NOVA_LITE, ROUTES, SOL, Route, Usage
from pjt03.run_control.model_policy import REQUEST_FIELDS, request_issue

CONNECT_TIMEOUT, RESPONSE_SECONDS, MAX_REPLY_BYTES = 10, 120, 1_048_576
BEDROCK_REGION, NOVA_MODEL = "us-east-1", NOVA_LITE.model
BEDROCK_URL = f"https://bedrock-runtime.{BEDROCK_REGION}.amazonaws.com"
ENDPOINTS = {
    "openai": ("api.openai.com", "/v1/responses"),
    "google": ("generativelanguage.googleapis.com", "/v1beta/interactions"),
}
ALLOWED_ROUTES = (*ROUTES.values(), HYDROGEN, NOVA_LITE)
_OPENAI_STAGE_ROUTES = {
    "select": (LUNA,),
    "check": (LUNA, SOL),
    "article": (SOL, LUNA),
    "question": (SOL,),
}
BEDROCK_CONFIG = Config(
    retries={"total_max_attempts": 1, "mode": "standard"},
    proxies={},
    connect_timeout=CONNECT_TIMEOUT,
    read_timeout=RESPONSE_SECONDS,
    ignore_configured_endpoint_urls=True,
)
HTTPSConnection = http.client.HTTPSConnection
_CODE_RE = re.compile(r"[A-Za-z0-9._:-]{1,64}")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass(frozen=True)
class WireReply:
    status: int
    body: dict[str, Any] = field(repr=False)
    code: str = field(default="", repr=False)
    retry_after: str = field(default="", repr=False)
    parameter: str = field(default="", repr=False)

    def bad_request(self):
        return request_issue(self.code, self.parameter) if self.status == 400 else None


def bedrock_runtime_client(session: boto3.session.Session):
    """Build a pinned us-east-1 Bedrock Runtime client with no retries, proxies, or URL override."""
    return session.client(
        "bedrock-runtime",
        region_name=BEDROCK_REGION,
        endpoint_url=BEDROCK_URL,
        config=BEDROCK_CONFIG,
    )


def _check_route(route: object) -> Route:
    if type(route) is Route and route in ALLOWED_ROUTES:
        return route
    raise ConfigError("ROUTE_DENIED")


def _int(v: object) -> int | None:
    return v if type(v) is int and v >= 0 else None


def _opt(d: dict[str, Any], *keys: str) -> int | None:
    found: int | None = None
    for k in keys:
        if k in d:
            if (v := _int(d[k])) is None or (found is not None and v != found):
                return None
            found = v
    return 0 if found is None else found


def _code(v: object) -> str:
    return v if type(v) is str and _CODE_RE.fullmatch(v) else ""


def _total_ok(u: dict[str, Any], key: str, base: int, extra: int = 0) -> bool:
    if key not in u:
        return True
    return (t := _int(u[key])) is not None and t in ((base, base + extra) if extra else (base,))


def _retry_after(src: Any) -> str:
    if hasattr(src, "getheader"):
        raw: object = src.getheader("Retry-After")
    else:
        it = (
            src.getheaders()
            if hasattr(src, "getheaders")
            else (src.items() if isinstance(src, Mapping) else ())
        )
        raw = next((v for k, v in it if type(k) is str and k.lower() == "retry-after"), None)
    s = raw.strip() if type(raw) is str else ""
    return s if s and len(s) <= 128 and all(0x20 <= ord(c) <= 0x7E for c in s) else ""


def _parse_json(raw: bytes) -> dict[str, Any] | None:
    def pairs(items):
        out = {}
        for k, v in items:
            if k in out:
                raise ValueError
            out[k] = v
        return out

    def reject(_):
        raise ValueError

    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=reject)
    except UnicodeDecodeError, ValueError, OverflowError, RecursionError:
        return None
    return obj if type(obj) is dict else None


def _error_code(provider: str, body: dict[str, Any]) -> str:
    err = body.get("error")
    if type(err) is not dict:
        return ""
    if provider == "openai":
        return _code(err.get("code")) or _code(err.get("type"))
    # Google often sends a numeric code and a generic status. Prefer explicit detail.
    details = err.get("details")
    if type(details) is list:
        for entry in details:
            if type(entry) is dict and (reason := _code(entry.get("reason"))):
                return reason
    return _code(err.get("code")) or _code(err.get("status"))


def response_format(route: Route, *, stage: str | None = None, legacy_selection=False) -> dict:
    """Constrain OpenAI wire formats by route or explicit rehearsal stage. Semantic checks remain mandatory."""
    checked = _check_route(route)
    if stage is None:
        if checked == LUNA:
            resolved = "select"
        elif checked == SOL:
            resolved = "check"
        else:
            raise ConfigError("ROUTE_DENIED")
    else:
        if type(stage) is not str or checked not in _OPENAI_STAGE_ROUTES.get(stage, ()):
            raise ConfigError("ROUTE_DENIED")
        resolved = stage
    if resolved in ("article", "question"):
        return {"type": "json_object"}

    def obj(**props):
        return dict(
            type="object", additionalProperties=False, properties=props, required=list(props)
        )

    string = {"type": "string"}
    integer = {"type": "integer"}
    numbers = {"type": "array", "items": integer}
    optional_num = {"type": ["integer", "null"]}
    optional_text = {"type": ["string", "null"]}
    if resolved == "select":
        name = "selection"
        schema = obj(
            primary=optional_num,
            **(
                dict(related={**numbers, "maxItems": 1}, topic=optional_text)
                if legacy_selection
                else {}
            ),
            relation=optional_text,
            strength=string,
            reason=string,
            evidence=optional_num,
            condition=optional_num,
            deadline=optional_text,
            deadline_evidence=optional_num,
            **({"nearest_topic": optional_text} if legacy_selection else {}),
            proximity=optional_text,
        )
    else:
        name = "verification"
        tags = {"type": "array", "items": string}
        verdict = obj(kind=string, verdict=string, evidence=tags, reason=string)
        claim = obj(tag=string, verdicts={"type": "array", "items": verdict})
        schema = obj(reference=string, claims={"type": "array", "items": claim})
    return dict(type="json_schema", name=name, strict=True, schema=schema)


def openai_headers(api_key: str) -> dict[str, str]:
    return {
        "Content-Type": "application/json; charset=utf-8",
        "Accept": "application/json",
        "Accept-Encoding": "identity",
        "User-Agent": "PJT03-Model/0.1",
        "Authorization": f"Bearer {api_key}",
    }


def _http_request(
    route: Route,
    instruction: str,
    user_text: str,
    max_outputs: int,
    api_key: str,
    *,
    stage: str | None = None,
    legacy_selection=False,
):
    if stage is not None and route.provider != "openai":
        raise ConfigError("ROUTE_DENIED")
    if route.provider == "openai":
        fmt = response_format(route, stage=stage, legacy_selection=legacy_selection)
        dev_prompt = instruction
        if fmt["type"] == "json_object" and "json" not in dev_prompt.lower():
            dev_prompt = f"{dev_prompt}\nReturn JSON."
        headers = openai_headers(api_key)
        obj: dict[str, Any] = {
            "model": route.model,
            "input": [
                {"role": "developer", "content": dev_prompt},
                {"role": "user", "content": user_text},
            ],
            "reasoning": {"effort": route.effort},
            "text": {"format": fmt},
            "max_output_tokens": max_outputs,
            "store": False,
            "prompt_cache_options": {"mode": "explicit"},
        }
    else:
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "User-Agent": "PJT03-Model/0.1",
            "x-goog-api-key": api_key,
            "Api-Revision": "2026-05-20",
        }
        obj = {
            "model": route.model,
            "input": user_text,
            "system_instruction": instruction,
            "response_format": {"type": "text", "mime_type": "application/json"},
            "store": False,
            "cache_control": {"mode": "off"},
            "generation_config": {"thinking_level": route.effort, "max_output_tokens": max_outputs},
        }
    body = json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    return headers, body


def request_bytes(route, instruction, data, max_outputs, *, stage):
    """Size the exact editorial HTTP body without credentials or transport."""
    _, payload = _http_request(
        route, instruction, data.decode("utf-8"), max_outputs, "", stage=stage
    )
    return len(payload)


def _close_sock(sock: Any) -> None:
    with suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)


def _send_http_once(
    route: Route,
    headers: dict[str, str],
    payload: bytes,
    factory: Any,
    *,
    diagnose: bool = False,
    timeout_s: float | None = None,
    sock_holder: list[Any] | None = None,
) -> WireReply:
    def uncertain(reason):
        # Opt in only for the search ledger. Never echo a provider's response or exception.
        return WireReply(0, {}, reason if diagnose else "")

    deadline = None
    host, path = ENDPOINTS[route.provider]
    make = factory or HTTPSConnection
    conn = resp = watch = None
    end_mono = None if timeout_s is None else monotonic() + timeout_s
    connect_timeout = CONNECT_TIMEOUT if timeout_s is None else min(CONNECT_TIMEOUT, timeout_s)
    read_timeout = RESPONSE_SECONDS if timeout_s is None else min(RESPONSE_SECONDS, timeout_s)
    try:
        conn = make(host, port=443, timeout=connect_timeout, context=ssl.create_default_context())
        if hasattr(conn, "connect"):
            conn.connect()
        if end_mono is not None:
            left = end_mono - monotonic()
            if left <= 0:
                return uncertain("TIMEOUT")
            read_timeout = min(RESPONSE_SECONDS, left)
        deadline = monotonic() + read_timeout
        if (sock := getattr(conn, "sock", None)) is not None:
            if sock_holder is not None:
                sock_holder[0] = sock
            sock.settimeout(read_timeout)
            watch = Timer(read_timeout, _close_sock, args=(sock,))
            watch.start()
        conn.request("POST", path, body=payload, headers=headers)
        resp = conn.getresponse()
        status = getattr(resp, "status", None)
        if type(status) is not int or not 100 <= status <= 599:
            return WireReply(0, {})
        ra, raw = _retry_after(resp), resp.read(MAX_REPLY_BYTES + 1)
        if monotonic() >= deadline:
            return uncertain("TIMEOUT")
        if type(raw) is not bytes:
            return WireReply(0, {})
        if status == 200:
            if len(raw) > MAX_REPLY_BYTES:
                return uncertain("REPLY_TOO_LARGE")
            if getattr(resp, "length", 0):
                return uncertain("REPLY_TRUNCATED")
            body = _parse_json(raw)
            return WireReply(200, body, "", ra) if body is not None else uncertain("INVALID_JSON")
        err = _parse_json(raw) if len(raw) <= MAX_REPLY_BYTES else None
        error = (err or {}).get("error")
        param = error.get("param") if status == 400 and isinstance(error, dict) else None
        field_name = param if isinstance(param, str) and param in REQUEST_FIELDS else ""
        return WireReply(
            status, {}, _error_code(route.provider, err) if err else "", ra, field_name
        )
    except TimeoutError:
        return uncertain("TIMEOUT")
    except (OSError, HTTPException) as exc:
        if deadline is not None and monotonic() >= deadline:
            return uncertain("TIMEOUT")
        if isinstance(exc, http.client.IncompleteRead):
            return uncertain("REPLY_TRUNCATED")
        return WireReply(0, {})
    finally:
        if watch is not None:
            watch.cancel()
            watch.join()
        for obj in (resp, conn):
            if obj is not None and hasattr(obj, "close"):
                with suppress(Exception):
                    obj.close()


def _send_http_direct(
    route: Route,
    headers: dict[str, str],
    payload: bytes,
    factory: Any,
    *,
    diagnose: bool = False,
    timeout_s: float | None = None,
) -> WireReply:
    """Direct single HTTP call without consulting rehearsal context.

    When timeout_s is set, DNS resolution, connect, send and read share one wall-clock bound.
    """
    if timeout_s is None:
        return _send_http_once(route, headers, payload, factory, diagnose=diagnose)
    if timeout_s <= 0:
        return WireReply(0, {}, "TIMEOUT" if diagnose else "")
    result: list[WireReply] = []
    sock_holder: list[Any] = [None]

    def run() -> None:
        result.append(
            _send_http_once(
                route,
                headers,
                payload,
                factory,
                diagnose=diagnose,
                timeout_s=timeout_s,
                sock_holder=sock_holder,
            )
        )

    worker = Thread(target=run, daemon=True)
    worker.start()
    worker.join(timeout=timeout_s)
    if worker.is_alive():
        if sock_holder[0] is not None:
            _close_sock(sock_holder[0])
        return WireReply(0, {}, "TIMEOUT" if diagnose else "")
    return result[0] if result else WireReply(0, {}, "TIMEOUT" if diagnose else "")


def _send_http(
    route: Route, headers: dict[str, str], payload: bytes, factory: Any, *, diagnose: bool = False
) -> WireReply:
    from pjt03.common.rehearsal import rehearsal

    if io := rehearsal.get():
        return io.send(route, payload)
    return _send_http_direct(route, headers, payload, factory, diagnose=diagnose)


def _send_bedrock(
    route: Route, instruction: str, user_text: str, max_outputs: int, client: Any
) -> WireReply:
    try:
        raw = client.converse(
            modelId=route.model,
            system=[{"text": instruction}],
            messages=[{"role": "user", "content": [{"text": user_text}]}],
            inferenceConfig={"maxTokens": max_outputs},
        )
    except ClientError as exc:
        resp = exc.response if type(getattr(exc, "response", None)) is dict else {}
        meta = resp.get("ResponseMetadata")
        status = meta.get("HTTPStatusCode") if type(meta) is dict else None
        if type(status) is not int or not 100 <= status <= 599 or status == 200:
            return WireReply(0, {})
        err = resp.get("Error")
        code = _code(err.get("Code")) if type(err) is dict else ""
        return WireReply(status, {}, code, _retry_after(meta.get("HTTPHeaders")))
    except BotoCoreError, OSError:
        return WireReply(0, {})
    if type(raw) is not dict:
        return WireReply(0, {})
    ra = ""
    if "ResponseMetadata" in raw:
        meta = raw["ResponseMetadata"]
        status = meta.get("HTTPStatusCode", 200) if type(meta) is dict else None
        if type(status) is not int or not 100 <= status <= 599:
            return WireReply(0, {})
        ra = _retry_after(meta.get("HTTPHeaders"))
        if status != 200:
            return WireReply(status, {}, "", ra)
    return WireReply(200, {k: v for k, v in raw.items() if k != "ResponseMetadata"}, "", ra)


def send_once(
    route: Route,
    instruction: str,
    data: bytes,
    max_outputs: int,
    *,
    api_key: str | None = None,
    bedrock_client: Any = None,
    connection_factory: Any = None,
    stage: str | None = None,
    legacy_selection=False,
) -> WireReply:
    """Send one opt-in model request with explicit credentials and no retries."""
    checked = _check_route(route)
    if stage is not None and checked.provider != "openai":
        raise ConfigError("ROUTE_DENIED")
    if (
        type(instruction) is not str
        or not instruction.strip()
        or type(data) is not bytes
        or not data
        or type(max_outputs) is not int
        or max_outputs <= 0
    ):
        raise ConfigError("CONFIG_INVALID")
    try:
        instruction.encode("utf-8")
        user_text = data.decode("utf-8")
    except UnicodeError:
        raise ConfigError("CONFIG_INVALID") from None
    if not user_text.strip():
        raise ConfigError("CONFIG_INVALID")
    if checked.provider == "bedrock":
        if (
            api_key is not None
            or connection_factory is not None
            or not callable(getattr(bedrock_client, "converse", None))
        ):
            raise ConfigError("CONFIG_INVALID")
        if (meta := getattr(bedrock_client, "meta", None)) is not None:
            region = getattr(meta, "region_name", None)
            svc = getattr(getattr(meta, "service_model", None), "service_name", None)
            if getattr(meta, "endpoint_url", BEDROCK_URL) != BEDROCK_URL:
                raise ConfigError("ROUTE_DENIED")
            if (isinstance(region, str) and region != BEDROCK_REGION) or (
                isinstance(svc, str) and svc != "bedrock-runtime"
            ):
                raise ConfigError("ROUTE_DENIED")
        return _send_bedrock(checked, instruction, user_text, max_outputs, bedrock_client)
    if (
        bedrock_client is not None
        or type(api_key) is not str
        or not api_key
        or any(not 0x21 <= ord(c) <= 0x7E for c in api_key)
    ):
        raise ConfigError("CONFIG_INVALID")
    headers, payload = _http_request(
        checked,
        instruction,
        user_text,
        max_outputs,
        api_key,
        stage=stage,
        legacy_selection=legacy_selection,
    )
    return _send_http(checked, headers, payload, connection_factory)


def _valid_model(route: Route, body: dict[str, Any]) -> bool:
    if route.provider == "bedrock":
        return all(body[k] == route.model for k in ("model", "modelId") if k in body)
    if "model" not in body:
        return True
    m = body["model"]
    if type(m) is not str:
        return False
    if m == route.model or (route.provider == "google" and m == f"models/{route.model}"):
        return True
    prefix = route.model + "-"
    if (
        route.provider == "openai"
        and m.startswith(prefix)
        and _DATE_RE.fullmatch(s := m.removeprefix(prefix))
    ):
        with suppress(ValueError):
            return date.fromisoformat(s).isoformat() == s
    return False


def _modality_ok(items: object, expected: int) -> bool:
    if items is None:
        return True
    if type(items) is not list:
        return False
    vals = [_int(x.get("tokens")) if type(x) is dict else None for x in items]
    return not any(v is None for v in vals) and sum(vals) in (0, expected)


def _openai_decode(body: dict[str, Any]) -> tuple[str | None, Usage | None]:
    text: str | None = None
    if (
        ("object" not in body or body["object"] == "response")
        and body.get("status") == "completed"
        and body.get("error") is None
        and body.get("incomplete_details") is None
        and type(output := body.get("output")) is list
        and output
    ):
        found: list[str] = []
        for it in output:
            if type(it) is not dict:
                break
            if it.get("type") == "reasoning":
                if "status" in it and it["status"] not in (None, "completed"):
                    break
                continue
            if (
                it.get("type") != "message"
                or it.get("role") != "assistant"
                or ("status" in it and it["status"] != "completed")
                or type(c := it.get("content")) is not list
                or len(c) != 1
                or type(p := c[0]) is not dict
                or p.get("type") != "output_text"
                or ("annotations" in p and p["annotations"] not in (None, []))
                or type(s := p.get("text")) is not str
                or not s.strip()
            ):
                break
            found.append(s)
        else:
            if len(found) == 1 and output[-1].get("type") == "message":
                text = found[0]
    u = body.get("usage")
    if type(u) is not dict:
        return text, None
    inputs, out_total = _int(u.get("input_tokens")), _int(u.get("output_tokens"))
    in_det, out_det = u.get("input_tokens_details"), u.get("output_tokens_details")
    if inputs is None or out_total is None or type(in_det) is not dict or type(out_det) is not dict:
        return text, None
    cr, thinking = _int(in_det.get("cached_tokens")), _int(out_det.get("reasoning_tokens"))
    cw_in, cw_top = _opt(in_det, "cache_write_tokens"), _opt(u, "cache_write_tokens")
    if (
        cr is None
        or thinking is None
        or cw_in is None
        or cw_top is None
        or ("cache_write_tokens" in in_det and "cache_write_tokens" in u and cw_in != cw_top)
    ):
        return text, None
    cw = cw_in if "cache_write_tokens" in in_det else cw_top
    visible = out_total - thinking
    if visible < 0 or cr > inputs or not _total_ok(u, "total_tokens", inputs + out_total, cw):
        return text, None
    return text, Usage(inputs, visible, thinking, cr, cw)


def _gemini_decode(body: dict[str, Any]) -> tuple[str | None, Usage | None]:
    text: str | None = None
    if (
        body.get("status") == "completed"
        and body.get("error") is None
        and body.get("incomplete_details") is None
        and body.get("block_reason") is None
        and ("finish_reason" not in body or body["finish_reason"] in (None, "STOP", "stop"))
        and "outputs" not in body
        and type(steps := body.get("steps")) is list
        and steps
        and all(type(s) is dict and s.get("type") == "thought" for s in steps[:-1])
        and type(last := steps[-1]) is dict
        and last.get("type") == "model_output"
        and type(parts := last.get("content")) is list
        and len(parts) == 1
        and type(part := parts[0]) is dict
        and part.get("type") == "text"
        and not part.get("annotations")
        and type(value := part.get("text")) is str
        and value.strip()
    ):
        text = value
    u = body.get("usage")
    if type(u) is not dict or (inputs := _int(u.get("total_input_tokens"))) is None:
        return text, None
    total = _int(u["total_tokens"]) if "total_tokens" in u else None
    if (
        ("total_tokens" in u and total is None)
        or _opt(u, "total_tool_use_tokens") != 0
        or not _modality_ok(u.get("tool_use_tokens_by_modality"), 0)
    ):
        return text, None
    visible = _int(u["total_output_tokens"]) if "total_output_tokens" in u else None
    thinking = _int(u["total_thought_tokens"]) if "total_thought_tokens" in u else None
    if ("total_output_tokens" in u and visible is None) or (
        "total_thought_tokens" in u and thinking is None
    ):
        return text, None
    if total is not None and (visible is None or thinking is None):
        if visible is None and total == inputs + (thinking or 0):
            visible = 0
        if thinking is None and total == inputs + (visible or 0):
            thinking = 0
    cr = _opt(u, "total_cached_tokens")
    cw = _opt(u, "total_cache_write_tokens", "cache_write_tokens")
    if (
        visible is None
        or thinking is None
        or cr is None
        or cw is None
        or cr > inputs
        or not _modality_ok(u.get("cached_tokens_by_modality"), cr)
        or not _total_ok(u, "total_tokens", inputs + visible + thinking, cw)
    ):
        return text, None
    return text, Usage(inputs, visible, thinking, cr, cw)


def _bedrock_decode(body: dict[str, Any]) -> tuple[str | None, Usage | None]:
    text: str | None = None
    if (
        body.get("stopReason") == "end_turn"
        and type(out := body.get("output")) is dict
        and out.keys() == {"message"}
        and type(msg := out["message"]) is dict
        and msg.get("role") == "assistant"
        and type(c := msg.get("content")) is list
        and len(c) == 1
        and type(p := c[0]) is dict
        and p.keys() == {"text"}
        and type(s := p["text"]) is str
        and s.strip()
    ):
        text = s
    u = body.get("usage")
    if type(u) is not dict:
        return text, None
    inputs, visible = _int(u.get("inputTokens")), _int(u.get("outputTokens"))
    cr, cw = _opt(u, "cacheReadInputTokens"), _opt(u, "cacheWriteInputTokens")
    if (
        inputs is None
        or visible is None
        or cr is None
        or cw is None
        or _opt(u, "reasoningTokens") != 0
        or _opt(u, "thinkingTokens") != 0
        or not _total_ok(u, "totalTokens", inputs + visible, cr + cw)
    ):
        return text, None
    return text, Usage(inputs, visible, 0, cr, cw)


_DECODERS = {"openai": _openai_decode, "google": _gemini_decode, "bedrock": _bedrock_decode}


def decode_reply(route: Route, reply: WireReply) -> tuple[str | None, Usage | None]:
    """Decode one provider WireReply into (single final text, Usage), preserving known usage."""
    checked = _check_route(route)
    if not isinstance(reply, WireReply):
        raise ConfigError("CONFIG_INVALID")
    if type(reply.status) is not int or reply.status != 200 or type(reply.body) is not dict:
        return None, None
    if not _valid_model(checked, reply.body):
        return None, None
    return _DECODERS[checked.provider](reply.body)
