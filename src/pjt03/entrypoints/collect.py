"""The scheduling boundary accepts only a timestamp; callers inject trusted dependencies."""

import contextlib
import hmac
import json
import logging
import math
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, fields
from datetime import date, datetime, timedelta

import boto3
from botocore.config import Config

from pjt03.adapters.dynamo import Store
from pjt03.adapters.feed_http import HttpsFeed
from pjt03.administration.policy import PublicConnection
from pjt03.collection.collector import Collector
from pjt03.collection.materials import COURSE_POLICY, MATERIAL_EXPIRES_AT
from pjt03.common.clock import (
    CANDIDATE_START,
    EPOCH,
    JST,
    OBSERVE_START,
    Clock,
    millis,
    observation_schedule,
    utc,
)
from pjt03.common.config import (
    IDENTIFIER,
    ConfigError,
    Settings,
    Source,
    digest,
    encoded,
    load_sources,
)

COURSE_REGION = "us-east-1"
COURSE_FUNCTION = "pjt03-course-observe-collect"
COURSE_DYNAMODB_ENDPOINT = f"https://dynamodb.{COURSE_REGION}.amazonaws.com"
ALLOWED_FEED_URL = "https://rss.arxiv.org/rss/cs.CL"
ARXIV_TERMS_URL = "https://info.arxiv.org/help/api/tou.html"
ALLOWED_HOURS_JST = (18,)
ALLOWED_ISSUE_WEEKDAYS = (0, 1, 2, 3, 4)
ALLOWED_MIN_INTERVAL_S = 3600
MAX_MANIFEST_BYTES = 8192
MATERIALS_POLICY_ENV = "PJT03_MATERIALS_POLICY"
APPROVED_MATERIALS_POLICY = COURSE_POLICY
MATERIALS_CAPTURE_STOP = CANDIDATE_START
MATERIALS_MAX_EXPIRES_AT = MATERIAL_EXPIRES_AT

CODE_REV_RE = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", re.ASCII)
SHA256_RE = re.compile(r"[0-9a-f]{64}", re.ASCII)

MANIFEST_KEYS = frozenset({"source", "tested", "enabled_at", "probe_wait"})
SOURCE_KEYS = frozenset(f.name for f in fields(Source))
KNOWN_STATUSES = frozenset(
    {
        "DONE",
        "INCOMPLETE",
        "SKIPPED",
        "FAILED",
        "MISSED",
        "BLOCKED",
        "READY",
        "WAITING",
        "CALLING",
        "STAGED",
    }
)
KNOWN_REASONS = frozenset(
    {
        "OK",
        "ALREADY_DONE",
        "NOT_MODIFIED",
        "GAP_SUSPECTED",
        "NO_DUE_SLOT",
        "SOURCE_DISABLED",
        "TOO_EARLY",
        "INVALID_EVENT",
        "CONFIG_INVALID",
        "PURPOSE_DENIED",
        "STORE_CONFLICT",
        "LEASE_LOST",
        "LEASE_BUSY",
        "REVISION_MISMATCH",
        "WINDOW_CLOSED",
        "TIME_SLICE",
        "RETRY_LIMIT",
        "FETCH_REFUSED",
        "TEMPORARY_FAILURE",
        "FETCH_CONFIG_ERROR",
        "OUTCOME_UNKNOWN",
        "RETRY_AFTER_REVIEW",
        "INVALID_FEED",
        "OPERATOR_CLOSED",
        "NON_PUBLIC",
        "UNEXPECTED",
    }
)
KNOWN_COUNT_KEYS = ("received", "outside", "held", "duplicate", "created", "updated", "known")

logging.getLogger(__name__).setLevel(logging.INFO)


def _diagnose(exc: Exception) -> None:
    # Only the last application frame, without paths, exception arguments or local data.
    location = {"module": __name__, "function": "dispatch", "line": 0}
    tb = exc.__traceback__
    while tb is not None:
        module = tb.tb_frame.f_globals.get("__name__", "")
        name = tb.tb_frame.f_code.co_name
        if (
            module.startswith("pjt03.")
            and all(part.isidentifier() for part in module.split("."))
            and name.isidentifier()
        ):
            location = dict(module=module, function=name, line=tb.tb_lineno)
        tb = tb.tb_next
    cls = type(exc)
    kind = (
        cls.__name__
        if cls.__module__.split(".")[0] in {"builtins", "pjt03", "botocore", "ssl", "socket"}
        and cls.__name__.isidentifier()
        else "Exception"
    )
    logging.getLogger(__name__).error(
        json.dumps(dict(reason="UNEXPECTED", error_type=kind, **location))
    )


def _parse_event(event: object) -> datetime:
    if not isinstance(event, dict) or set(event) != {"scheduled_at"}:
        raise ValueError
    value = event["scheduled_at"]
    if not isinstance(value, str):
        raise ValueError
    at = utc(datetime.fromisoformat(value))
    if at.minute % 15 or at.second or at.microsecond:
        raise ValueError
    return at


def dispatch(event: object, service: Collector, sources: tuple[Source, ...]) -> dict:
    try:
        at = _parse_event(event)
    except TypeError, ValueError, OverflowError:
        return {"status": "FAILED", "reason": "INVALID_EVENT", "results": []}

    started = service.clock.monotonic()
    results = []
    for source in sources:
        try:
            result = service.collect(source, at, invocation_start=started).public()
        except Exception as exc:
            _diagnose(exc)
            # Neither log nor re-raise exception text: it may contain RSS or credentials.
            # A CALLING job will be reconciled after lease expiry.
            result = {"source_id": source.source_id, "status": "FAILED", "reason": "UNEXPECTED"}
        results.append(result)
    due = [row for row in results if row["reason"] != "NO_DUE_SLOT"]
    if not due:
        return {"status": "SKIPPED", "reason": "NO_DUE_SLOT", "results": results}
    return {
        "status": "DONE" if all(row["status"] == "DONE" for row in due) else "INCOMPLETE",
        "results": results,
    }


@dataclass(frozen=True)
class MaterialsConsent:
    policy_id: str
    source_id: str
    source_fingerprint: str
    terms_url: str
    capture_stop: datetime
    max_expires_at: datetime


@dataclass(frozen=True)
class _CourseConfig:
    settings: Settings
    source: Source
    policy_id: str
    activated_at: datetime
    probe_wait: int
    code_rev: str
    dependency_hash: str
    config_hash: str
    remaining_s: Callable[[], float]
    materials: MaterialsConsent | None = None


def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ConfigError()
        out[key] = value
    return out


def _reject_json_token(_: str) -> object:
    raise ConfigError()


def _parse_manifest(raw_manifest: str, expected_sha256: str) -> tuple[Source, str, datetime, int]:
    if not SHA256_RE.fullmatch(expected_sha256):
        raise ConfigError()
    try:
        raw_bytes = raw_manifest.encode()
    except UnicodeEncodeError:
        raise ConfigError() from None
    if not raw_bytes or len(raw_bytes) > MAX_MANIFEST_BYTES:
        raise ConfigError()
    if not hmac.compare_digest(digest(raw_bytes), expected_sha256):
        raise ConfigError()
    try:
        parsed = json.loads(
            raw_manifest,
            object_pairs_hook=_no_duplicate_keys,
            parse_float=_reject_json_token,
            parse_constant=_reject_json_token,
        )
    except json.JSONDecodeError, ConfigError, RecursionError:
        raise ConfigError() from None
    if (
        type(parsed) is not dict
        or set(parsed) != MANIFEST_KEYS
        or raw_manifest != json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))
    ):
        raise ConfigError()

    raw_source = parsed["source"]
    tested = parsed["tested"]
    enabled_at = parsed["enabled_at"]
    probe_wait = parsed["probe_wait"]
    if (
        type(raw_source) is not dict
        or set(raw_source) != SOURCE_KEYS
        or type(tested) is not str
        or not SHA256_RE.fullmatch(tested)
        or type(enabled_at) is not int
        or type(probe_wait) is not int
        or enabled_at <= 0
        or probe_wait < 0
    ):
        raise ConfigError()

    sources = load_sources(encoded([raw_source]))
    if len(sources) != 1:
        raise ConfigError()
    src = sources[0]
    if json.loads(encoded(asdict(src))) != raw_source:
        raise ConfigError()
    if not hmac.compare_digest(tested, src.fingerprint):
        raise ConfigError()

    policy_id = src.policy_id
    observe_start_ms = millis(OBSERVE_START)
    candidate_start_ms = millis(CANDIDATE_START)
    expected_source_id = "rss_" + digest(ALLOWED_FEED_URL.encode())[:20]
    if (
        src.source_id != expected_source_id
        or src.feed_url != ALLOWED_FEED_URL
        or not src.enabled
        or not src.allow_fetch
        or not src.allow_metadata
        or src.allow_description
        or src.allow_body
        or src.allow_model_input
        or src.allow_description_hash
        or src.allow_body_hash
        or src.hours_jst != ALLOWED_HOURS_JST
        or src.issue_weekdays != ALLOWED_ISSUE_WEEKDAYS
        or src.feed_kind != "daily"
        or src.min_interval_s != ALLOWED_MIN_INTERVAL_S
        or src.strip_query_keys != ()
        or src.reviewed_on is None
        or src.expires_at != candidate_start_ms
        or enabled_at < observe_start_ms
        or enabled_at >= src.expires_at
        or probe_wait <= 0
        or probe_wait > enabled_at + ALLOWED_MIN_INTERVAL_S * 1000
    ):
        raise ConfigError()
    expected_policy_id = (
        "review-" + digest(encoded([src.source_id, ARXIV_TERMS_URL, src.reviewed_on]))[:24]
    )
    if policy_id is None or policy_id != expected_policy_id:
        raise ConfigError()

    activated_at = EPOCH + timedelta(milliseconds=enabled_at)
    if date.fromisoformat(src.reviewed_on) > activated_at.astimezone(JST).date():
        raise ConfigError()
    return src, policy_id, activated_at, probe_wait


def _make_remaining_s(context: object) -> Callable[[], float]:
    fn_name = getattr(context, "function_name", None)
    if fn_name is not None and fn_name != COURSE_FUNCTION:
        raise ConfigError()
    remaining_ms = getattr(context, "get_remaining_time_in_millis", None)
    if not callable(remaining_ms):
        raise ConfigError()

    def remaining_s() -> float:
        ms = remaining_ms()
        if isinstance(ms, bool) or not isinstance(ms, int | float) or not math.isfinite(ms):
            raise ConfigError()
        return ms / 1000.0

    remaining_s()
    return remaining_s


def _resolve_materials_consent(
    env: Mapping[str, str], settings: Settings, source: Source, verified_fingerprint: str
) -> MaterialsConsent | None:
    raw_policy = env.get(MATERIALS_POLICY_ENV)
    if raw_policy is None or raw_policy == "":
        return None
    if not isinstance(raw_policy, str) or raw_policy != APPROVED_MATERIALS_POLICY:
        raise ConfigError()
    expected_source_id = "rss_" + digest(ALLOWED_FEED_URL.encode())[:20]
    if (
        settings.env != "course"
        or settings.purpose != "observe"
        or settings.endpoint is not None
        or settings.local_observe
        or source.source_id != expected_source_id
        or source.feed_url != ALLOWED_FEED_URL
        or not isinstance(verified_fingerprint, str)
        or not SHA256_RE.fullmatch(verified_fingerprint)
        or not hmac.compare_digest(verified_fingerprint, source.fingerprint)
        or not source.enabled
        or not source.allow_fetch
        or not source.allow_metadata
        or source.allow_description
        or source.allow_body
        or source.allow_model_input
        or source.allow_description_hash
        or source.allow_body_hash
        or source.reviewed_on is None
        or source.expires_at != millis(MATERIALS_CAPTURE_STOP)
    ):
        raise ConfigError()
    expected_review_policy = (
        "review-" + digest(encoded([source.source_id, ARXIV_TERMS_URL, source.reviewed_on]))[:24]
    )
    if source.policy_id != expected_review_policy:
        raise ConfigError()
    if MATERIALS_CAPTURE_STOP >= MATERIALS_MAX_EXPIRES_AT:
        raise ConfigError()
    return MaterialsConsent(
        policy_id=APPROVED_MATERIALS_POLICY,
        source_id=source.source_id,
        source_fingerprint=source.fingerprint,
        terms_url=ARXIV_TERMS_URL,
        capture_stop=MATERIALS_CAPTURE_STOP,
        max_expires_at=MATERIALS_MAX_EXPIRES_AT,
    )


def _materials_active(config: _CourseConfig, now: datetime, at: datetime, slot: datetime) -> bool:
    consent = config.materials
    if consent is None:
        return False
    return (
        config.settings.fetch_enabled
        and config.settings.env == "course"
        and config.settings.purpose == "observe"
        and consent.policy_id == APPROVED_MATERIALS_POLICY
        and consent.source_id == config.source.source_id
        and SHA256_RE.fullmatch(consent.source_fingerprint) is not None
        and hmac.compare_digest(consent.source_fingerprint, config.source.fingerprint)
        and consent.terms_url == ARXIV_TERMS_URL
        and now < consent.capture_stop
        and at < consent.capture_stop
        and slot < consent.capture_stop
        and now < consent.max_expires_at
    )


def _build_material_writer(client, config: _CourseConfig):
    consent = config.materials
    if consent is None:
        raise ConfigError()
    from pjt03.collection.materials import DynamoMaterialWriter, MaterialPermit

    return DynamoMaterialWriter(
        client=client,
        settings=config.settings,
        permit=MaterialPermit(
            source_id=consent.source_id,
            source_fingerprint=consent.source_fingerprint,
            policy_id=consent.policy_id,
            capture_end=millis(consent.capture_stop),
            expires_at=millis(consent.max_expires_at),
        ),
    )


def _load_course_config(env: Mapping[str, str], context: object) -> _CourseConfig:
    settings = Settings.from_env(env)
    if settings.env != "course" or settings.purpose != "observe":
        raise ConfigError("PURPOSE_DENIED")
    if settings.endpoint is not None or settings.local_observe:
        raise ConfigError()
    if (
        env.get("AWS_REGION") != COURSE_REGION
        or env.get("AWS_LAMBDA_FUNCTION_NAME") != COURSE_FUNCTION
    ):
        raise ConfigError()

    code_rev = env.get("PJT03_CODE_REV")
    dependency_hash = env.get("PJT03_DEPENDENCY_HASH")
    raw_manifest = env.get("PJT03_OBSERVE_MANIFEST")
    manifest_sha256 = env.get("PJT03_MANIFEST_SHA256")
    if (
        not isinstance(code_rev, str)
        or not CODE_REV_RE.fullmatch(code_rev)
        or not isinstance(dependency_hash, str)
        or not SHA256_RE.fullmatch(dependency_hash)
        or not isinstance(raw_manifest, str)
        or not isinstance(manifest_sha256, str)
    ):
        raise ConfigError()

    source, policy_id, activated_at, probe_wait = _parse_manifest(raw_manifest, manifest_sha256)
    materials = _resolve_materials_consent(env, settings, source, source.fingerprint)
    remaining_s = _make_remaining_s(context)
    config_payload: dict[str, object] = {
        "settings": asdict(settings),
        "region": COURSE_REGION,
        "function_name": COURSE_FUNCTION,
        "manifest_sha256": manifest_sha256,
    }
    if materials is not None:
        config_payload["materials"] = {
            "policy_id": materials.policy_id,
            "source_id": materials.source_id,
            "source_fingerprint": materials.source_fingerprint,
            "terms_url": materials.terms_url,
            "capture_stop": millis(materials.capture_stop),
            "max_expires_at": millis(materials.max_expires_at),
        }
    config_hash = digest(encoded(config_payload))
    return _CourseConfig(
        settings=settings,
        source=source,
        policy_id=policy_id,
        activated_at=activated_at,
        probe_wait=probe_wait,
        code_rev=code_rev,
        dependency_hash=dependency_hash,
        config_hash=config_hash,
        remaining_s=remaining_s,
        materials=materials,
    )


def course_client(settings: Settings):
    """DynamoDB client for course observation using the Lambda execution role only."""
    if settings != Settings("course", "observe", None, True, False):
        raise ConfigError("PURPOSE_DENIED")
    client = boto3.session.Session(region_name=COURSE_REGION).client(
        "dynamodb",
        region_name=COURSE_REGION,
        endpoint_url=None,
        config=Config(
            retries={"total_max_attempts": 1},
            proxies={},
            connect_timeout=2,
            read_timeout=5,
            ignore_configured_endpoint_urls=True,
        ),
    )
    if client.meta.endpoint_url != COURSE_DYNAMODB_ENDPOINT:
        client.close()
        raise ConfigError("PURPOSE_DENIED")
    return client


def _known(value: object, allowed: frozenset[str], fallback: str) -> str:
    return value if isinstance(value, str) and value in allowed else fallback


def _safe_counts(raw: object) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    return {
        key: raw[key]
        for key in KNOWN_COUNT_KEYS
        if key in raw and type(raw[key]) is int and raw[key] >= 0
    }


def _log_summary(outcome: dict) -> None:
    status = _known(outcome.get("status"), KNOWN_STATUSES, "FAILED")
    entry: dict[str, object] = {"status": status}
    results = outcome.get("results")
    row = (
        results[0]
        if isinstance(results, list) and len(results) == 1 and isinstance(results[0], dict)
        else None
    )
    if "reason" in outcome:
        entry["reason"] = _known(outcome.get("reason"), KNOWN_REASONS, "UNEXPECTED")
    elif row is not None and "reason" in row:
        entry["reason"] = _known(row.get("reason"), KNOWN_REASONS, "UNEXPECTED")
    elif status not in ("DONE", "SKIPPED"):
        entry["reason"] = "UNEXPECTED"
    if row is not None:
        sid = row.get("source_id")
        if isinstance(sid, str) and IDENTIFIER.fullmatch(sid):
            entry["source_id"] = sid
        counts = _safe_counts(row.get("counts"))
        if counts:
            entry["counts"] = counts
        for key in ("attempt_no", "resume_count"):
            val = row.get(key)
            if type(val) is int and val >= 0:
                entry[key] = val
    logger = logging.getLogger(__name__)
    payload = json.dumps(entry, sort_keys=True, separators=(",", ":"))
    if status in ("DONE", "SKIPPED"):
        logger.info(payload)
    else:
        logger.warning(payload)


def handler(event: object, context: object) -> dict:
    def finish(outcome: dict) -> dict:
        _log_summary(outcome)
        return outcome

    try:
        config = _load_course_config(os.environ, context)
        try:
            at = _parse_event(event)
        except TypeError, ValueError, OverflowError:
            return finish({"status": "FAILED", "reason": "INVALID_EVENT", "results": []})

        if not config.settings.fetch_enabled:
            return finish({"status": "SKIPPED", "reason": "SOURCE_DISABLED", "results": []})

        clock = Clock()
        now = utc(clock.now())
        now_ms = millis(now)
        today = now.astimezone(JST).date()
        if (
            now < OBSERVE_START
            or now >= CANDIDATE_START
            or at < OBSERVE_START
            or at >= CANDIDATE_START
        ):
            return finish({"status": "SKIPPED", "reason": "NO_DUE_SLOT", "results": []})
        if not config.source.permitted(now_ms, today):
            return finish({"status": "SKIPPED", "reason": "SOURCE_DISABLED", "results": []})
        if now_ms < config.probe_wait:
            return finish({"status": "SKIPPED", "reason": "NO_DUE_SLOT", "results": []})
        slot, _ = observation_schedule(at, config.source.hours_jst)
        if slot < config.activated_at or slot < OBSERVE_START or slot >= CANDIDATE_START:
            return finish({"status": "SKIPPED", "reason": "NO_DUE_SLOT", "results": []})
        if at > now:
            return finish({"status": "SKIPPED", "reason": "TOO_EARLY", "results": []})

        feed = HttpsFeed(
            {config.policy_id: config.source.fingerprint},
            connection_factory=PublicConnection,
        )
        with contextlib.closing(course_client(config.settings)) as client:
            store = Store(client, config.settings)
            extra = (
                {"material_writer": _build_material_writer(client, config)}
                if _materials_active(config, now, at, slot)
                else {}
            )
            service = Collector(
                store,
                clock,
                feed,
                activated_at=config.activated_at,
                code_rev=config.code_rev,
                config_hash=config.config_hash,
                dependency_hash=config.dependency_hash,
                remaining_s=config.remaining_s,
                **extra,
            )
            outcome = dispatch(event, service, (config.source,))
        return finish(outcome)
    except ConfigError as exc:
        raw_reason = exc.args[0] if exc.args else "CONFIG_INVALID"
        reason = (
            raw_reason if raw_reason in ("CONFIG_INVALID", "PURPOSE_DENIED") else "CONFIG_INVALID"
        )
        return finish({"status": "FAILED", "reason": reason, "results": []})
    except Exception as exc:
        _diagnose(exc)
        return finish({"status": "FAILED", "reason": "UNEXPECTED", "results": []})
