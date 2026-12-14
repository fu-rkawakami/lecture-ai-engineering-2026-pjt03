"""Offline tests for optional arXiv cs.CL materials consent wiring in collect.py."""

import json
import logging
import os
from contextlib import closing
from dataclasses import asdict, replace
from datetime import UTC, datetime
from types import SimpleNamespace
from xml.sax.saxutils import escape

import boto3
import pytest
from botocore.config import Config
from moto import mock_aws

from pjt03.adapters.dynamo import Store
from pjt03.adapters.feed_http import HttpsFeed, Reply
from pjt03.administration.policy import PublicConnection, as_source, identifier
from pjt03.common.clock import CANDIDATE_START, JST, Clock, millis
from pjt03.common.config import ConfigError, Settings, Source, digest, encoded
from pjt03.common.result import Result
from pjt03.entrypoints import collect

ARXIV_URL = "https://rss.arxiv.org/rss/cs.CL"
ARXIV_TERMS_URL = "https://info.arxiv.org/help/api/tou.html"
APPROVED_POLICY = "arxiv-cs-cl-abstract-20261214"
ACTIVATED_JST = datetime(2026, 12, 14, 17, 36, tzinfo=JST)
PROBE_WAIT_JST = datetime(2026, 12, 14, 18, 34, tzinfo=JST)
EVENT_1845 = {"scheduled_at": "2026-12-14T09:45:00Z"}
CODE_REV = "a" * 40
DEP_HASH = "b" * 64
FLAT_LOG_KEYS = frozenset({"status", "reason", "counts", "source_id", "attempt_no", "resume_count"})


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch, tmp_path):
    proxies = {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}
    for key in list(os.environ):
        if key.startswith(("PJT03_", "AWS_")) or key.lower() in proxies:
            monkeypatch.delenv(key, raising=False)
    for key, val in (
        ("AWS_EC2_METADATA_DISABLED", "true"),
        ("AWS_DEFAULT_REGION", "us-east-1"),
        ("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "missing-credentials")),
        ("AWS_CONFIG_FILE", str(tmp_path / "missing-config")),
        ("AWS_ACCESS_KEY_ID", "testing"),
        ("AWS_SECRET_ACCESS_KEY", "testing"),
        ("AWS_SESSION_TOKEN", "testing"),
    ):
        monkeypatch.setenv(key, val)


def _make_context(
    remaining_ms: object = 900_000, function_name: str = "pjt03-course-observe-collect"
) -> object:
    return SimpleNamespace(
        function_name=function_name,
        get_remaining_time_in_millis=lambda: remaining_ms,
    )


def _make_source(**overrides) -> Source:
    base = as_source(
        identifier(ARXIV_URL),
        dict(
            name="arXiv cs.CL",
            feed_url=ARXIV_URL,
            terms=ARXIV_TERMS_URL,
            reviewed_on="2026-12-14",
            expires_on="2026-12-27",
            allow_fetch=True,
            allow_metadata=True,
            hours_jst=[18],
            min_interval_s=3600,
            feed_kind="daily",
            issue_weekdays=[0, 1, 2, 3, 4],
        ),
    )
    return replace(base, **overrides) if overrides else base


def _set_valid_env(
    monkeypatch,
    *,
    fetch_enabled: str = "true",
    materials_policy: str | None = None,
    src: Source | None = None,
) -> tuple[Source, str]:
    source = src or _make_source()
    raw_bytes = encoded(
        {
            "source": json.loads(encoded(asdict(source))),
            "tested": source.fingerprint,
            "enabled_at": millis(ACTIVATED_JST),
            "probe_wait": millis(PROBE_WAIT_JST),
        }
    )
    raw_manifest, manifest_sha = raw_bytes.decode("utf-8"), digest(raw_bytes)
    for key, val in (
        ("PJT03_ENV", "course"),
        ("PJT03_PURPOSE", "observe"),
        ("PJT03_FETCH_ENABLED", fetch_enabled),
        ("PJT03_LOCAL_OBSERVE", "false"),
        ("AWS_REGION", "us-east-1"),
        ("AWS_LAMBDA_FUNCTION_NAME", "pjt03-course-observe-collect"),
        ("PJT03_CODE_REV", CODE_REV),
        ("PJT03_DEPENDENCY_HASH", DEP_HASH),
        ("PJT03_OBSERVE_MANIFEST", raw_manifest),
        ("PJT03_MANIFEST_SHA256", manifest_sha),
    ):
        monkeypatch.setenv(key, val)
    if materials_policy is not None:
        monkeypatch.setenv("PJT03_MATERIALS_POLICY", materials_policy)
    else:
        monkeypatch.delenv("PJT03_MATERIALS_POLICY", raising=False)
    return source, manifest_sha


def _expected_base_config_hash(settings: Settings, manifest_sha: str) -> str:
    return digest(
        encoded(
            {
                "settings": asdict(settings),
                "region": "us-east-1",
                "function_name": "pjt03-course-observe-collect",
                "manifest_sha256": manifest_sha,
            }
        )
    )


def _forbid_io(monkeypatch) -> None:
    def fail(msg: str):
        return lambda *args, **kwargs: pytest.fail(msg)

    monkeypatch.setattr(collect, "course_client", fail("unexpected DynamoDB client access"))
    monkeypatch.setattr(boto3.session.Session, "client", fail("unexpected boto3 client"))
    monkeypatch.setattr(HttpsFeed, "get", fail("unexpected HTTP access"))
    monkeypatch.setattr(PublicConnection, "connect", fail("unexpected HTTP access"))


def _patch_clock(monkeypatch, at: datetime) -> None:
    target = at.astimezone(UTC)
    monkeypatch.setattr(Clock, "now", lambda self: target)


def _install_fake_writer(monkeypatch, writer_cls):
    monkeypatch.setattr("pjt03.collection.materials.DynamoMaterialWriter", writer_cls)


def _create_course_table() -> None:
    cfg = Config(ignore_configured_endpoint_urls=True, proxies={})
    with closing(
        boto3.session.Session(region_name="us-east-1").client(
            "dynamodb", region_name="us-east-1", config=cfg
        )
    ) as client:
        client.create_table(
            TableName="pjt03-course-observe",
            BillingMode="PAY_PER_REQUEST",
            KeySchema=[
                {"AttributeName": "pk", "KeyType": "HASH"},
                {"AttributeName": "sk", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[{"AttributeName": k, "AttributeType": "S"} for k in ("pk", "sk")],
        )


def _synthetic_arxiv_rss(*items: tuple[str, str, str, str]) -> bytes:
    pub = "Mon, 14 Dec 2026 00:00:00 -0500"
    entries = "".join(
        f"<item><title>{escape(t)}</title><link>https://arxiv.org/abs/{escape(pid)}</link>"
        f'<guid isPermaLink="false">oai:arXiv.org:{escape(pid)}v1</guid><pubDate>{pub}</pubDate>'
        f"<dc:creator>{escape(au)}</dc:creator><arxiv:announce_type>new</arxiv:announce_type>"
        f"<category>cs.CL</category><description>arXiv:{escape(pid)}v1 Abstract: {escape(ab)}"
        "</description></item>"
        for pid, t, ab, au in items
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0" '
        'xmlns:arxiv="http://arxiv.org/schemas/atom" xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f"<channel><title>cs.CL</title><link>https://arxiv.org/</link><pubDate>{pub}</pubDate>"
        "<lastBuildDate>Mon, 14 Dec 2026 05:00:11 +0000</lastBuildDate>"
        f"{entries}</channel></rss>"
    ).encode()


def _summary_logs(caplog) -> list[dict]:
    entries = [
        json.loads(r.message) for r in caplog.records if r.name == "pjt03.entrypoints.collect"
    ]
    summaries = [e for e in entries if "error_type" not in e]
    for entry in summaries:
        assert set(entry) <= FLAT_LOG_KEYS
    return summaries


@pytest.mark.parametrize("policy_value", [None, ""])
def test_default_and_empty_policy_preserve_hash_and_collect_metadata_only(
    monkeypatch, caplog, policy_value
):
    caplog.set_level(logging.INFO, logger="pjt03.entrypoints.collect")
    title_tok, abs_tok, auth_tok = "SYNTH_MAT_TITLE_1", "SYNTH_MAT_ABS_2", "SYNTH_MAT_AUTH_3"
    payload = _synthetic_arxiv_rss(("2612.00101", title_tok, abs_tok, auth_tok))

    with mock_aws():
        _create_course_table()
        src, manifest_sha = _set_valid_env(monkeypatch, materials_policy=policy_value)
        config = collect._load_course_config(os.environ, _make_context())
        expected_hash = _expected_base_config_hash(config.settings, manifest_sha)
        assert config.materials is None
        assert config.config_hash == expected_hash
        assert config.source == src
        assert not config.source.allow_description and not config.source.allow_body
        assert not config.source.allow_model_input
        assert not config.source.allow_description_hash and not config.source.allow_body_hash

        monkeypatch.setattr(
            HttpsFeed,
            "get",
            lambda self, source, headers: Reply(200, payload, {"ETag": '"synth-mat-off"'}),
        )
        _patch_clock(monkeypatch, datetime(2026, 12, 14, 18, 45, tzinfo=JST))
        outcome = collect.handler(EVENT_1845, _make_context())
        assert outcome["status"] == "DONE"
        assert outcome["results"][0]["reason"] == "OK"
        assert outcome["results"][0]["counts"]["created"] == 1

        settings = Settings("course", "observe", None, True, False)
        with closing(collect.course_client(settings)) as client:
            store = Store(client, settings)
            run = store.get(f"SRC#{src.source_id}", "RUN#20261214T0900Z")
            assert run["config_hash"] == expected_hash
            items_repr = repr(client.scan(TableName="pjt03-course-observe")["Items"])
            assert abs_tok not in items_repr and auth_tok not in items_repr

    assert _summary_logs(caplog)[-1]["reason"] == "OK"
    for text in (repr(outcome), caplog.text):
        assert title_tok not in text and abs_tok not in text and auth_tok not in text


@pytest.mark.parametrize("policy_value", [None, ""])
def test_default_and_empty_policy_omit_writer_argument(monkeypatch, policy_value):
    _set_valid_env(monkeypatch, materials_policy=policy_value)
    _patch_clock(monkeypatch, datetime(2026, 12, 14, 18, 45, tzinfo=JST))
    monkeypatch.setattr(boto3.session.Session, "client", lambda *a, **kw: pytest.fail("no boto3"))
    monkeypatch.setattr(HttpsFeed, "get", lambda *a, **kw: pytest.fail("no HTTP"))
    monkeypatch.setattr(PublicConnection, "connect", lambda *a, **kw: pytest.fail("no socket"))
    _install_fake_writer(
        monkeypatch, lambda *a, **kw: pytest.fail("MaterialWriter must not be constructed")
    )

    class FakeClient:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    client = FakeClient()
    monkeypatch.setattr(collect, "course_client", lambda settings: client)

    seen_kwargs: list[dict] = []

    class SpyCollector:
        def __init__(self, store, clock, transport, **kwargs):
            self.clock = clock
            seen_kwargs.append(kwargs)

        def collect(self, source, scheduled_at, *, invocation_start=None):
            return Result(source.source_id, "20261214T0900Z", "DONE", "OK", attempt_no=1)

    monkeypatch.setattr(collect, "Collector", SpyCollector)
    outcome = collect.handler(EVENT_1845, _make_context())
    assert outcome["status"] == "DONE"
    assert client.closed is True
    assert len(seen_kwargs) == 1
    assert "material_writer" not in seen_kwargs[0]


def test_opt_in_policy_pins_config_hash_and_wires_writer_with_shared_client(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="pjt03.entrypoints.collect")
    src, manifest_sha = _set_valid_env(monkeypatch, materials_policy=APPROVED_POLICY)
    config = collect._load_course_config(os.environ, _make_context())
    base_hash = _expected_base_config_hash(config.settings, manifest_sha)

    consent = config.materials
    assert consent is not None
    assert consent.policy_id == APPROVED_POLICY
    assert consent.source_id == src.source_id
    assert consent.source_fingerprint == src.fingerprint
    assert consent.terms_url == ARXIV_TERMS_URL
    assert consent.capture_stop == datetime(2026, 12, 28, tzinfo=JST)
    assert consent.max_expires_at == datetime(2027, 2, 12, tzinfo=JST)
    assert consent.max_expires_at.isoformat() == "2027-02-12T00:00:00+09:00"
    assert config.source == src
    assert config.settings == Settings("course", "observe", None, True, False)
    assert config.config_hash != base_hash
    assert config.config_hash == digest(
        encoded(
            {
                "settings": asdict(config.settings),
                "region": "us-east-1",
                "function_name": "pjt03-course-observe-collect",
                "manifest_sha256": manifest_sha,
                "materials": {
                    "policy_id": APPROVED_POLICY,
                    "source_id": src.source_id,
                    "source_fingerprint": src.fingerprint,
                    "terms_url": ARXIV_TERMS_URL,
                    "capture_stop": millis(datetime(2026, 12, 28, tzinfo=JST)),
                    "max_expires_at": millis(datetime(2027, 2, 12, tzinfo=JST)),
                },
            }
        )
    )

    monkeypatch.setattr(boto3.session.Session, "client", lambda *a, **kw: pytest.fail("no boto3"))
    monkeypatch.setattr(HttpsFeed, "get", lambda *a, **kw: pytest.fail("no HTTP"))
    monkeypatch.setattr(PublicConnection, "connect", lambda *a, **kw: pytest.fail("no socket"))
    _patch_clock(monkeypatch, datetime(2026, 12, 14, 18, 45, tzinfo=JST))

    class FakeClient:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    clients: list[FakeClient] = []

    def fake_course_client(settings):
        assert settings == config.settings
        c = FakeClient()
        clients.append(c)
        return c

    monkeypatch.setattr(collect, "course_client", fake_course_client)

    writer_calls: list[dict] = []

    class FakeMaterialWriter:
        def __init__(self, *, client, settings, permit):
            writer_calls.append(
                {
                    "client": client,
                    "settings": settings,
                    "permit": permit,
                    "writer": self,
                }
            )

    _install_fake_writer(monkeypatch, FakeMaterialWriter)

    collector_calls: list[dict] = []

    class SpyCollector:
        def __init__(self, store, clock, transport, **kwargs):
            self.clock = clock
            collector_calls.append({"store": store, "transport": transport, "kwargs": kwargs})

        def collect(self, source, scheduled_at, *, invocation_start=None):
            return Result(source.source_id, "20261214T0900Z", "DONE", "OK", attempt_no=1)

    monkeypatch.setattr(collect, "Collector", SpyCollector)
    outcome = collect.handler(EVENT_1845, _make_context())

    assert outcome["status"] == "DONE"
    assert outcome["results"][0]["reason"] == "OK"
    assert len(clients) == 1 and clients[0].closed is True
    assert len(writer_calls) == 1
    assert len(collector_calls) == 1
    assert writer_calls[0]["client"] is clients[0]
    assert writer_calls[0]["client"] is collector_calls[0]["store"].client
    assert writer_calls[0]["settings"] == config.settings
    assert writer_calls[0]["permit"].source_id == config.source.source_id
    assert writer_calls[0]["permit"].source_fingerprint == config.source.fingerprint
    assert writer_calls[0]["permit"].policy_id == APPROVED_POLICY
    assert collector_calls[0]["kwargs"]["material_writer"] is writer_calls[0]["writer"]
    assert collector_calls[0]["kwargs"]["config_hash"] == config.config_hash
    assert _summary_logs(caplog) == [
        {
            "status": "DONE",
            "reason": "OK",
            "source_id": src.source_id,
            "counts": {
                "received": 0,
                "outside": 0,
                "held": 0,
                "duplicate": 0,
                "created": 0,
                "updated": 0,
                "known": 0,
            },
            "attempt_no": 1,
            "resume_count": 0,
        }
    ]
    assert APPROVED_POLICY not in caplog.text


@pytest.mark.parametrize("fetch_enabled", ["true", "false"])
@pytest.mark.parametrize(
    "bad_policy",
    [
        "true",
        "false",
        "0",
        "1",
        "none",
        "off",
        " ",
        f" {APPROVED_POLICY}",
        f"{APPROVED_POLICY} ",
        f"{APPROVED_POLICY}\n",
        APPROVED_POLICY.upper(),
        "arxiv-cs-cl-abstract-20261215",
        "arxiv-cs-ai-abstract-20261214",
        "日本語-SECRET-POLICY-999",
    ],
)
def test_invalid_materials_policy_fails_closed_before_client(
    monkeypatch, caplog, fetch_enabled, bad_policy
):
    caplog.set_level(logging.INFO, logger="pjt03.entrypoints.collect")
    _forbid_io(monkeypatch)
    _install_fake_writer(
        monkeypatch, lambda *a, **kw: pytest.fail("MaterialWriter must not be called")
    )
    monkeypatch.setattr(collect, "Collector", lambda *a, **kw: pytest.fail("Collector not allowed"))
    _set_valid_env(monkeypatch, fetch_enabled=fetch_enabled, materials_policy=bad_policy)

    outcome = collect.handler(EVENT_1845, _make_context())
    assert outcome == {"status": "FAILED", "reason": "CONFIG_INVALID", "results": []}
    assert _summary_logs(caplog) == [{"status": "FAILED", "reason": "CONFIG_INVALID"}]
    assert "SECRET-POLICY-999" not in caplog.text


def test_opt_in_disabled_or_after_capture_stop_skips_without_client_or_writer(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="pjt03.entrypoints.collect")
    _forbid_io(monkeypatch)
    _install_fake_writer(
        monkeypatch, lambda *a, **kw: pytest.fail("MaterialWriter must not be called")
    )

    _set_valid_env(monkeypatch, fetch_enabled="false", materials_policy=APPROVED_POLICY)
    assert collect.handler(EVENT_1845, _make_context()) == {
        "status": "SKIPPED",
        "reason": "SOURCE_DISABLED",
        "results": [],
    }

    _set_valid_env(monkeypatch, fetch_enabled="true", materials_policy=APPROVED_POLICY)
    _patch_clock(monkeypatch, CANDIDATE_START)
    assert collect.handler({"scheduled_at": "2026-12-27T14:45:00Z"}, _make_context()) == {
        "status": "SKIPPED",
        "reason": "NO_DUE_SLOT",
        "results": [],
    }

    monkeypatch.setenv("PJT03_PURPOSE", "candidate")
    assert collect.handler(EVENT_1845, _make_context()) == {
        "status": "FAILED",
        "reason": "PURPOSE_DENIED",
        "results": [],
    }

    _set_valid_env(monkeypatch, fetch_enabled="true", materials_policy=APPROVED_POLICY)
    config = collect._load_course_config(os.environ, _make_context())
    in_window_now = datetime(2026, 12, 27, 23, 45, tzinfo=JST).astimezone(UTC)
    in_window_slot = datetime(2026, 12, 27, 18, 0, tzinfo=JST).astimezone(UTC)
    stop_utc = CANDIDATE_START.astimezone(UTC)
    assert collect._materials_active(config, in_window_now, in_window_now, in_window_slot) is True
    assert collect._materials_active(config, stop_utc, in_window_now, in_window_slot) is False
    assert collect._materials_active(config, in_window_now, stop_utc, in_window_slot) is False
    assert collect._materials_active(config, in_window_now, in_window_now, stop_utc) is False

    assert config.materials is not None
    wrong_fp = replace(config, materials=replace(config.materials, source_fingerprint="0" * 64))
    wrong_sid = replace(config, materials=replace(config.materials, source_id="rss_" + "0" * 20))
    assert collect._materials_active(wrong_fp, in_window_now, in_window_now, in_window_slot) is (
        False
    )
    assert collect._materials_active(wrong_sid, in_window_now, in_window_now, in_window_slot) is (
        False
    )


def test_materials_consent_binding_rejects_mismatched_source_fingerprint_and_bounds():
    settings = Settings("course", "observe", None, True, False)
    src = _make_source()
    env = {"PJT03_MATERIALS_POLICY": APPROVED_POLICY}

    consent = collect._resolve_materials_consent(env, settings, src, src.fingerprint)
    assert consent is not None and consent.source_fingerprint == src.fingerprint

    for bad_settings, bad_src, bad_fp in (
        (settings, src, "0" * 64),
        (settings, src, "not-hex"),
        (settings, src, "日" * 64),
        (
            settings,
            replace(src, source_id="arxiv_cs_cl"),
            replace(src, source_id="arxiv_cs_cl").fingerprint,
        ),
        (
            settings,
            replace(src, feed_url="https://rss.arxiv.org/rss/cs.AI"),
            replace(src, feed_url="https://rss.arxiv.org/rss/cs.AI").fingerprint,
        ),
        (
            settings,
            replace(src, policy_id="review-" + "0" * 24),
            replace(src, policy_id="review-" + "0" * 24).fingerprint,
        ),
        (
            settings,
            replace(src, expires_at=millis(CANDIDATE_START) + 1),
            replace(src, expires_at=millis(CANDIDATE_START) + 1).fingerprint,
        ),
        (
            settings,
            replace(src, expires_at=None),
            replace(src, expires_at=None).fingerprint,
        ),
        (
            settings,
            replace(src, allow_description_hash=True),
            replace(src, allow_description_hash=True).fingerprint,
        ),
        (
            settings,
            replace(src, allow_model_input=True),
            replace(src, allow_model_input=True).fingerprint,
        ),
        (Settings("course", "candidate", None, True, False), src, src.fingerprint),
    ):
        with pytest.raises(ConfigError):
            collect._resolve_materials_consent(env, bad_settings, bad_src, bad_fp)


def test_writer_config_error_fails_closed_before_http_and_closes_client(monkeypatch):
    _set_valid_env(monkeypatch, materials_policy=APPROVED_POLICY)
    _patch_clock(monkeypatch, datetime(2026, 12, 14, 18, 45, tzinfo=JST))
    monkeypatch.setattr(boto3.session.Session, "client", lambda *a, **kw: pytest.fail("no boto3"))
    monkeypatch.setattr(HttpsFeed, "get", lambda *a, **kw: pytest.fail("no HTTP"))
    monkeypatch.setattr(PublicConnection, "connect", lambda *a, **kw: pytest.fail("no socket"))

    class FakeClient:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    client = FakeClient()
    monkeypatch.setattr(collect, "course_client", lambda settings: client)

    class RejectingWriter:
        def __init__(self, *, client, settings, permit):
            raise ConfigError("PURPOSE_DENIED")

    _install_fake_writer(monkeypatch, RejectingWriter)
    monkeypatch.setattr(collect, "Collector", lambda *a, **kw: pytest.fail("Collector not allowed"))

    outcome = collect.handler(EVENT_1845, _make_context())
    assert outcome == {"status": "FAILED", "reason": "PURPOSE_DENIED", "results": []}
    assert client.closed is True
