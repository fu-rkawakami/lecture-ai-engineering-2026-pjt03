"""Offline regression tests for the PJT03 F01 course observation Lambda entrypoint."""

import json
import logging
import os
from contextlib import closing
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from xml.sax.saxutils import escape

import boto3
import pytest
from botocore.config import Config
from moto import mock_aws

from pjt03.adapters.dynamo import Store
from pjt03.adapters.feed_http import HttpsFeed, Reply
from pjt03.administration.policy import PublicConnection, as_source, identifier
from pjt03.common.clock import CANDIDATE_START, JST, OBSERVE_START, Clock, millis
from pjt03.common.config import ConfigError, Settings, Source, digest, encoded
from pjt03.entrypoints import collect

ARXIV_URL = "https://rss.arxiv.org/rss/cs.CL"
ARXIV_TERMS_URL = "https://info.arxiv.org/help/api/tou.html"
ACTIVATED_JST = datetime(2026, 12, 14, 17, 36, tzinfo=JST)
PROBE_WAIT_JST = datetime(2026, 12, 14, 18, 34, tzinfo=JST)
EVENT_1830 = {"scheduled_at": "2026-12-14T09:30:00Z"}
EVENT_1845 = {"scheduled_at": "2026-12-14T09:45:00Z"}
EVENT_1900 = {"scheduled_at": "2026-12-14T10:00:00Z"}
CODE_REV_40, CODE_REV_64, DEP_HASH = "a" * 40, "c" * 64, "b" * 64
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
    remaining_ms: object = 900_000, function_name: str | None = "pjt03-course-observe-collect"
) -> object:
    ns = SimpleNamespace(get_remaining_time_in_millis=lambda: remaining_ms)
    if function_name is not None:
        ns.function_name = function_name
    return ns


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
    src: Source | None = None,
    enabled_at: int | None = None,
    probe_wait: int | None = None,
    code_rev: str = CODE_REV_40,
    manifest_override: tuple[str, str] | None = None,
) -> Source:
    source = src or _make_source()
    if manifest_override is None:
        raw_bytes = encoded(
            {
                "source": json.loads(encoded(asdict(source))),
                "tested": source.fingerprint,
                "enabled_at": millis(ACTIVATED_JST) if enabled_at is None else enabled_at,
                "probe_wait": millis(PROBE_WAIT_JST) if probe_wait is None else probe_wait,
            }
        )
        raw_manifest, manifest_sha = raw_bytes.decode("utf-8"), digest(raw_bytes)
    else:
        raw_manifest, manifest_sha = manifest_override
    for key, val in (
        ("PJT03_ENV", "course"),
        ("PJT03_PURPOSE", "observe"),
        ("PJT03_FETCH_ENABLED", fetch_enabled),
        ("PJT03_LOCAL_OBSERVE", "false"),
        ("AWS_REGION", "us-east-1"),
        ("AWS_LAMBDA_FUNCTION_NAME", "pjt03-course-observe-collect"),
        ("PJT03_CODE_REV", code_rev),
        ("PJT03_DEPENDENCY_HASH", DEP_HASH),
        ("PJT03_OBSERVE_MANIFEST", raw_manifest),
        ("PJT03_MANIFEST_SHA256", manifest_sha),
    ):
        monkeypatch.setenv(key, val)
    return source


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


def _raw_logs(caplog) -> list[dict]:
    return [json.loads(r.message) for r in caplog.records if r.name == "pjt03.entrypoints.collect"]


def _summary_logs(caplog) -> list[dict]:
    summaries = [e for e in _raw_logs(caplog) if "error_type" not in e]
    for entry in summaries:
        assert set(entry) <= FLAT_LOG_KEYS
        assert "results" not in entry and "slot_id" not in entry and "scheduled_at" not in entry
    return summaries


def test_daily_collection_preserves_first_day_and_blinds_report(monkeypatch, caplog):
    """A change in retention must not refetch yesterday or leak the new abstract."""
    from pjt03.collection.report import build_observation_report

    title, text = "BLIND_TITLE_SEVEN", "BLIND_ABSTRACT_EIGHT"
    first = _synthetic_arxiv_rss(("2612.00003", title, "NO_RETENTION", "Anon"))
    second = (
        _synthetic_arxiv_rss(
            ("2612.00004", title, text, "Anon"),
            ("2612.00005", "ANOTHER_TITLE", "REJECT_THIS", "Anon"),
        )
        .replace(b"Mon, 14", b"Tue, 15")
        .replace(b"v1 Abstract:", b"v1 Announce Type: new\nAbstract:")
        .replace(b"arXiv:2612.00005v1 Announce", b"arXiv:2612.00005v2 Announce")
    )
    calls = []

    def fake_get(self, source, headers):
        calls.append(1)
        return Reply(200, first if len(calls) == 1 else second, {})

    with mock_aws(), closing(boto3.client("dynamodb", region_name="us-east-1")) as client:
        _create_course_table()
        src = _set_valid_env(monkeypatch)
        monkeypatch.setattr(HttpsFeed, "get", fake_get)
        _patch_clock(monkeypatch, datetime(2026, 12, 14, 18, 45, tzinfo=JST))
        assert collect.handler(EVENT_1845, _make_context())["status"] == "DONE"

        table = "pjt03-course-observe-materials"
        client.create_table(
            TableName=table,
            BillingMode="PAY_PER_REQUEST",
            KeySchema=[
                {"AttributeName": "pk", "KeyType": "HASH"},
                {"AttributeName": "sk", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[{"AttributeName": k, "AttributeType": "S"} for k in ("pk", "sk")],
        )
        monkeypatch.setenv("PJT03_MATERIALS_POLICY", "arxiv-cs-cl-abstract-20261214")
        _patch_clock(monkeypatch, datetime(2026, 12, 14, 19, tzinfo=JST))
        assert (
            collect.handler(EVENT_1900, _make_context())["results"][0]["reason"] == "ALREADY_DONE"
        )
        assert client.scan(TableName=table)["Count"] == 0

        now = datetime(2026, 12, 15, 18, tzinfo=JST)
        _patch_clock(monkeypatch, now)
        event = {"scheduled_at": "2026-12-15T09:00:00Z"}
        outcome = collect.handler(event, _make_context())
        assert outcome["status"] == "DONE" and outcome["results"][0]["counts"]["created"] == 2
        assert len(calls) == 2
        (row,) = client.scan(TableName=table)["Items"]
        assert row["text"] == {"S": text}
        expiry = millis(datetime(2027, 2, 12, tzinfo=JST))
        assert row["expires_at"] == {"N": str(expiry)}
        assert row["ttl"] == {"N": str(expiry // 1000)}
        store = Store(client, Settings("course", "observe", None, False))
        metadata = str(client.scan(TableName=store.table))
        for token in (text, "NO_RETENTION", "REJECT_THIS"):
            assert token not in metadata + caplog.text + str(outcome)
        report = build_observation_report(store, src, ACTIVATED_JST, now)
        assert [day["candidate_count"] for day in report["days"][:3]] == [1, 2, None]
        assert report["days"][0]["material"]["mode"] == "METADATA_ONLY"
        saved = report["days"][1]["material"]
        assert saved["saved_by_version"] == saved["unavailable"] == 1
        assert report["totals"]["confirmed_14d_distinct_candidates"] is None
        for token in (title, text, "2612.00004", src.source_id, src.feed_url):
            assert token not in str(report)


def test_dec14_activation_wait_collect_and_repeat(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="pjt03.entrypoints.collect")
    title_tok, abs_tok, auth_tok = "SYNTH_TITLE_991", "SYNTH_ABSTRACT_992", "SYNTH_AUTHOR_993"
    payload = _synthetic_arxiv_rss(
        ("2612.00001", title_tok, abs_tok, auth_tok),
        ("2612.00002", "Synthetic Paper Two", "Synthetic Abstract Two", "Synthetic Author B"),
    )
    calls: list[dict] = []

    def fake_get(self, source, headers):
        assert self.connection_factory is PublicConnection
        assert self.approved == {source.policy_id: source.fingerprint}
        calls.append({"url": source.feed_url, "headers": dict(headers)})
        return Reply(200, payload, {"ETag": '"synth-1"'})

    with mock_aws():
        _create_course_table()
        src = _set_valid_env(monkeypatch, code_rev=CODE_REV_64)
        for k, v in (
            ("AWS_ENDPOINT_URL", "http://127.0.0.1:8000"),
            ("AWS_ENDPOINT_URL_DYNAMODB", "http://127.0.0.1:8000"),
            ("HTTP_PROXY", "http://127.0.0.1:9999"),
            ("HTTPS_PROXY", "http://127.0.0.1:9999"),
        ):
            monkeypatch.setenv(k, v)
        monkeypatch.setattr(HttpsFeed, "get", fake_get)

        _patch_clock(monkeypatch, datetime(2026, 12, 14, 18, 30, tzinfo=JST))
        with monkeypatch.context() as m:
            m.setattr(collect, "course_client", lambda *a, **kw: pytest.fail("unexpected DB"))
            assert collect.handler(EVENT_1830, _make_context()) == {
                "status": "SKIPPED",
                "reason": "NO_DUE_SLOT",
                "results": [],
            }
        assert calls == []

        _patch_clock(monkeypatch, datetime(2026, 12, 14, 18, 45, tzinfo=JST))
        first = collect.handler(EVENT_1845, _make_context())
        row = first["results"][0]
        assert first["status"] == "DONE" and len(first["results"]) == 1
        assert (row["source_id"], row["slot_id"], row["status"], row["reason"]) == (
            src.source_id,
            "20261214T0900Z",
            "DONE",
            "OK",
        )
        assert row["attempt_no"] == 1 and row["resume_count"] == 0
        assert row["counts"]["received"] == 2 and row["counts"]["created"] == 2
        assert calls == [{"url": ARXIV_URL, "headers": {}}]

        _patch_clock(monkeypatch, datetime(2026, 12, 14, 19, 0, tzinfo=JST))
        second = collect.handler(EVENT_1900, _make_context())
        assert second["status"] == "DONE" and len(second["results"]) == 1
        assert second["results"][0]["reason"] == "ALREADY_DONE"
        assert second["results"][0]["slot_id"] == "20261214T0900Z"
        assert len(calls) == 1

        settings = Settings("course", "observe", None, True, False)
        with closing(collect.course_client(settings)) as client:
            cfg = client.meta.config
            # Check the resolved endpoint with both AWS endpoint overrides set above.
            # Botocore consumes the ignore flag before exposing the client configuration.
            assert (client.meta.endpoint_url, client.meta.region_name) == (
                "https://dynamodb.us-east-1.amazonaws.com",
                "us-east-1",
            )
            assert cfg.retries["total_max_attempts"] == 1
            assert (cfg.proxies, cfg.connect_timeout, cfg.read_timeout) == ({}, 2, 5)
            store = Store(client, settings)
            run = store.get(f"SRC#{src.source_id}", "RUN#20261214T0900Z")
            assert (run["status"], run["code_rev"], run["dependency_hash"], run["source_hash"]) == (
                "DONE",
                CODE_REV_64,
                DEP_HASH,
                src.fingerprint,
            )
            assert run["issue_state"] == "PUBLISHED"
            state = store.get(f"SRC#{src.source_id}", "STATE")
            assert state["last_success_slot"] == "20261214T0900Z"
            aid = digest(b"https://arxiv.org/abs/2612.00001")
            assert store.get(f"ARTICLE#{aid}", "META")["canonical_url"] == (
                "https://arxiv.org/abs/2612.00001"
            )
            vers = list(store.query(f"ARTICLE#{aid}", "VER#"))
            assert len(vers) == 1 and vers[0]["source_version"] == "v1"
            items_repr = repr(client.scan(TableName="pjt03-course-observe")["Items"])
            assert abs_tok not in items_repr and auth_tok not in items_repr

    logs = _summary_logs(caplog)
    assert [entry["reason"] for entry in logs] == ["NO_DUE_SLOT", "OK", "ALREADY_DONE"]
    assert (logs[1]["status"], logs[1]["source_id"], logs[1]["attempt_no"]) == (
        "DONE",
        src.source_id,
        1,
    )
    assert logs[1]["resume_count"] == 0 and logs[1]["counts"]["created"] == 2
    assert (logs[2]["status"], logs[2]["source_id"]) == ("DONE", src.source_id)
    for text in (repr(first), repr(second), caplog.text):
        assert title_tok not in text and abs_tok not in text and auth_tok not in text
    assert "2026-12-14T09:45:00Z" not in caplog.text and "2026-12-14T10:00:00Z" not in caplog.text


@pytest.mark.parametrize(
    ("now", "event", "enabled_at", "probe_wait", "reason"),
    [
        (
            datetime(2026, 12, 13, 23, 45, tzinfo=JST),
            {"scheduled_at": "2026-12-13T14:45:00Z"},
            None,
            None,
            "NO_DUE_SLOT",
        ),
        (CANDIDATE_START, {"scheduled_at": "2026-12-27T14:45:00Z"}, None, None, "NO_DUE_SLOT"),
        (
            datetime(2026, 12, 27, 18, 0, tzinfo=JST),
            {"scheduled_at": "2026-12-27T15:00:00Z"},
            None,
            None,
            "NO_DUE_SLOT",
        ),
        (PROBE_WAIT_JST - timedelta(milliseconds=1), EVENT_1830, None, None, "NO_DUE_SLOT"),
        (datetime(2026, 12, 14, 18, 40, tzinfo=JST), EVENT_1845, None, None, "TOO_EARLY"),
        (
            datetime(2026, 12, 14, 12, 0, tzinfo=JST),
            {"scheduled_at": "2026-12-14T03:00:00Z"},
            millis(OBSERVE_START),
            millis(OBSERVE_START) + 3_600_000,
            "NO_DUE_SLOT",
        ),
        (
            datetime(2026, 12, 14, 18, 15, tzinfo=JST),
            {"scheduled_at": "2026-12-14T09:15:00Z"},
            millis(datetime(2026, 12, 14, 18, 1, tzinfo=JST)),
            millis(datetime(2026, 12, 14, 18, 2, tzinfo=JST)),
            "NO_DUE_SLOT",
        ),
    ],
)
def test_outside_dates_early_wait_and_no_backdate_without_io(
    monkeypatch, caplog, now, event, enabled_at, probe_wait, reason
):
    caplog.set_level(logging.INFO, logger="pjt03.entrypoints.collect")
    _forbid_io(monkeypatch)
    _set_valid_env(monkeypatch, enabled_at=enabled_at, probe_wait=probe_wait)
    _patch_clock(monkeypatch, now)
    out = collect.handler(event, _make_context())
    assert out == {"status": "SKIPPED", "reason": reason, "results": []}
    assert _summary_logs(caplog) == [{"status": "SKIPPED", "reason": reason}]


def test_disabled_validates_config_without_io(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="pjt03.entrypoints.collect")
    with monkeypatch.context() as m:
        m.setattr(boto3.session.Session, "client", lambda *a, **kw: pytest.fail("unexpected boto3"))
        with pytest.raises(ConfigError, match="PURPOSE_DENIED"):
            collect.course_client(Settings("course", "observe", None, False, False))

    _forbid_io(monkeypatch)
    _set_valid_env(monkeypatch, fetch_enabled="false")
    assert collect.handler(EVENT_1845, _make_context()) == {
        "status": "SKIPPED",
        "reason": "SOURCE_DISABLED",
        "results": [],
    }
    assert _summary_logs(caplog)[-1] == {"status": "SKIPPED", "reason": "SOURCE_DISABLED"}
    bad_ev = {"scheduled_at": "2026-12-14T09:45:00Z", "PJT03_FETCH_ENABLED": "true"}
    assert collect.handler(bad_ev, _make_context()) == {
        "status": "FAILED",
        "reason": "INVALID_EVENT",
        "results": [],
    }
    monkeypatch.setenv("PJT03_MANIFEST_SHA256", "0" * 64)
    assert collect.handler(EVENT_1845, _make_context()) == {
        "status": "FAILED",
        "reason": "CONFIG_INVALID",
        "results": [],
    }


@pytest.mark.parametrize(
    ("env_updates", "expected_reason"),
    [
        (
            {
                "PJT03_ENV": "local",
                "PJT03_DDB_ENDPOINT": "http://127.0.0.1:8000",
                "PJT03_LOCAL_OBSERVE": "true",
            },
            "PURPOSE_DENIED",
        ),
        ({"PJT03_PURPOSE": "candidate"}, "PURPOSE_DENIED"),
        ({"PJT03_PURPOSE": "dev", "PJT03_FETCH_ENABLED": "false"}, "PURPOSE_DENIED"),
        ({"PJT03_DDB_ENDPOINT": "http://127.0.0.1:8000"}, "CONFIG_INVALID"),
        ({"PJT03_DDB_ENDPOINT": ""}, "CONFIG_INVALID"),
        ({"PJT03_LOCAL_OBSERVE": "true"}, "CONFIG_INVALID"),
        ({"PJT03_FETCH_ENABLED": "yes"}, "CONFIG_INVALID"),
        ({"AWS_REGION": "ap-northeast-1"}, "CONFIG_INVALID"),
        ({"AWS_LAMBDA_FUNCTION_NAME": "pjt03-other"}, "CONFIG_INVALID"),
        ({"PJT03_CODE_REV": "A" * 40}, "CONFIG_INVALID"),
        ({"PJT03_CODE_REV": "a" * 39}, "CONFIG_INVALID"),
        ({"PJT03_CODE_REV": "a" * 50}, "CONFIG_INVALID"),
        ({"PJT03_DEPENDENCY_HASH": "b" * 40}, "CONFIG_INVALID"),
        ({"PJT03_DEPENDENCY_HASH": "B" * 64}, "CONFIG_INVALID"),
        ({"PJT03_MANIFEST_SHA256": "0" * 64}, "CONFIG_INVALID"),
        ({"PJT03_MANIFEST_SHA256": "A" * 64}, "CONFIG_INVALID"),
        ({"PJT03_OBSERVE_MANIFEST": ""}, "CONFIG_INVALID"),
    ],
)
def test_invalid_env_rejected_without_io(monkeypatch, env_updates, expected_reason):
    _forbid_io(monkeypatch)
    _set_valid_env(monkeypatch)
    for key, value in env_updates.items():
        monkeypatch.setenv(key, value)
    assert collect.handler(EVENT_1845, _make_context()) == {
        "status": "FAILED",
        "reason": expected_reason,
        "results": [],
    }


@pytest.mark.parametrize(
    "bad_context",
    [
        None,
        SimpleNamespace(),
        _make_context("900000"),
        _make_context(True),
        _make_context(float("nan")),
        _make_context(function_name="wrong-function"),
    ],
)
def test_invalid_context_rejected_without_io(monkeypatch, bad_context):
    _forbid_io(monkeypatch)
    _set_valid_env(monkeypatch)
    assert collect.handler(EVENT_1845, bad_context) == {
        "status": "FAILED",
        "reason": "CONFIG_INVALID",
        "results": [],
    }


@pytest.mark.parametrize(
    "overrides",
    [
        {"source_id": "arxiv_cs_cl"},
        {"feed_url": "https://rss.arxiv.org/rss/cs.AI"},
        {"feed_url": "https://rss.arxiv.example.invalid/rss/cs.CL"},
        {"hours_jst": [6, 18]},
        {"hours_jst": [12]},
        {"issue_weekdays": [0, 1, 2, 3, 4, 5, 6]},
        {"feed_kind": "rolling", "issue_weekdays": [0, 1, 2, 3, 4, 5, 6]},
        {"min_interval_s": 60},
        {"min_interval_s": 7200},
        {"enabled": False},
        {"allow_fetch": False},
        {"allow_metadata": False},
        {"allow_model_input": True},
        {"allow_description_hash": True},
        {"allow_body_hash": True},
        {"allow_description": True},
        {"allow_body": True},
        {"strip_query_keys": ["utm_source"]},
        {"policy_id": None},
        {"policy_id": "review-" + "0" * 24},
        {"reviewed_on": None},
        {"reviewed_on": "2026-12-15"},
        {"expires_at": None},
        {"expires_at": millis(CANDIDATE_START) - 1},
        {"expires_at": millis(CANDIDATE_START) + 1},
        {"extra_field": True},
    ],
)
def test_invalid_source_envelope_rejected_without_io(monkeypatch, overrides):
    _forbid_io(monkeypatch)
    bad_source = json.loads(encoded(asdict(_make_source()))) | overrides
    raw = encoded(
        {
            "source": bad_source,
            "tested": digest(encoded(bad_source)),
            "enabled_at": millis(ACTIVATED_JST),
            "probe_wait": millis(PROBE_WAIT_JST),
        }
    )
    _set_valid_env(monkeypatch, manifest_override=(raw.decode("utf-8"), digest(raw)))
    assert collect.handler(EVENT_1845, _make_context()) == {
        "status": "FAILED",
        "reason": "CONFIG_INVALID",
        "results": [],
    }


def test_invalid_manifest_formats_and_bounds_rejected_without_io(monkeypatch):
    _forbid_io(monkeypatch)
    src = _make_source()
    source_dict = json.loads(encoded(asdict(src)))
    enabled_ms, wait_ms = millis(ACTIVATED_JST), millis(PROBE_WAIT_JST)
    base = {
        "source": source_dict,
        "tested": src.fingerprint,
        "enabled_at": enabled_ms,
        "probe_wait": wait_ms,
    }
    missing_src_field = {k: v for k, v in source_dict.items() if k != "allow_body"}
    bad_manifests = [
        json.dumps(base, sort_keys=True),
        encoded(base).decode("utf-8") + "\n",
        encoded(base).decode("utf-8")[:-1] + ',"probe_wait":1}',
        encoded({**base, "extra": 1}).decode("utf-8"),
        encoded({k: v for k, v in base.items() if k != "probe_wait"}).decode("utf-8"),
        encoded({**base, "tested": "f" * 64}).decode("utf-8"),
        encoded(
            {**base, "source": missing_src_field, "tested": digest(encoded(missing_src_field))}
        ).decode("utf-8"),
        encoded({**base, "enabled_at": millis(OBSERVE_START) - 1}).decode("utf-8"),
        encoded({**base, "enabled_at": millis(CANDIDATE_START)}).decode("utf-8"),
        encoded({**base, "enabled_at": 0}).decode("utf-8"),
        encoded({**base, "probe_wait": 0}).decode("utf-8"),
        encoded({**base, "probe_wait": -1}).decode("utf-8"),
        encoded({**base, "probe_wait": enabled_ms + 3_600_001}).decode("utf-8"),
        encoded({**base, "enabled_at": True}).decode("utf-8"),
        encoded({**base, "probe_wait": False}).decode("utf-8"),
    ]
    for raw in bad_manifests:
        _set_valid_env(monkeypatch, manifest_override=(raw, digest(raw.encode("utf-8"))))
        assert collect.handler(EVENT_1845, _make_context()) == {
            "status": "FAILED",
            "reason": "CONFIG_INVALID",
            "results": [],
        }
    compact_logical = json.dumps(base, ensure_ascii=False, separators=(",", ":"))
    _set_valid_env(
        monkeypatch,
        fetch_enabled="false",
        manifest_override=(compact_logical, digest(compact_logical.encode("utf-8"))),
    )
    assert collect.handler(EVENT_1845, _make_context()) == {
        "status": "SKIPPED",
        "reason": "SOURCE_DISABLED",
        "results": [],
    }


@pytest.mark.parametrize(
    "bad_event",
    [
        None,
        [],
        "2026-12-14T09:45:00Z",
        {},
        {"scheduled_at": 123},
        {"scheduled_at": "not-a-timestamp"},
        {"scheduled_at": "2026-12-14T09:45:00"},
        {"scheduled_at": "2026-12-14T09:05:00Z"},
        {"scheduled_at": "2026-12-14T09:45:01Z"},
        {"scheduled_at": "2026-12-14T09:45:00Z", "feed_url": "https://evil.example/rss"},
        {"scheduled_at": "2026-12-14T09:45:00Z", "fetch_enabled": True},
    ],
)
def test_invalid_events_rejected_without_io(monkeypatch, caplog, bad_event):
    caplog.set_level(logging.INFO, logger="pjt03.entrypoints.collect")
    _forbid_io(monkeypatch)
    _set_valid_env(monkeypatch)
    assert collect.handler(bad_event, _make_context()) == {
        "status": "FAILED",
        "reason": "INVALID_EVENT",
        "results": [],
    }
    assert _summary_logs(caplog) == [{"status": "FAILED", "reason": "INVALID_EVENT"}]
    assert "evil.example" not in caplog.text


def test_timeout_stops_before_http(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="pjt03.entrypoints.collect")
    with mock_aws():
        _create_course_table()
        src = _set_valid_env(monkeypatch)
        _patch_clock(monkeypatch, datetime(2026, 12, 14, 18, 45, tzinfo=JST))
        monkeypatch.setattr(HttpsFeed, "get", lambda *a, **kw: pytest.fail("unexpected HTTP fetch"))
        out = collect.handler(EVENT_1845, _make_context(remaining_ms=100_000))
        assert out["status"] == "INCOMPLETE"
        assert out["results"][0]["reason"] == "TIME_SLICE" and out["results"][0]["attempt_no"] == 0
    logs = _summary_logs(caplog)
    assert (
        len(logs) == 1 and logs[0]["status"] == "INCOMPLETE" and logs[0]["reason"] == "TIME_SLICE"
    )
    assert logs[0]["source_id"] == src.source_id


def test_handler_unexpected_exception_diagnosed_and_redacted(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="pjt03.entrypoints.collect")
    _set_valid_env(monkeypatch)
    _patch_clock(monkeypatch, datetime(2026, 12, 14, 18, 45, tzinfo=JST))
    secret = "SECRET_RAW_EXCEPTION_TEXT_441"

    def boom_client(*args, **kwargs):
        raise RuntimeError(secret)

    monkeypatch.setattr(collect, "course_client", boom_client)
    monkeypatch.setattr(HttpsFeed, "get", lambda *a, **kw: pytest.fail("unexpected HTTP"))
    out = collect.handler(EVENT_1845, _make_context())
    assert out == {"status": "FAILED", "reason": "UNEXPECTED", "results": []}
    assert secret not in repr(out) and secret not in caplog.text
    assert any(
        e.get("reason") == "UNEXPECTED" and e.get("error_type") == "RuntimeError"
        for e in _raw_logs(caplog)
    )
    assert _summary_logs(caplog) == [{"status": "FAILED", "reason": "UNEXPECTED"}]


def test_dispatch_unexpected_exception_diagnosed_and_redacted(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="pjt03.entrypoints.collect")
    with mock_aws():
        _create_course_table()
        src = _set_valid_env(monkeypatch)
        _patch_clock(monkeypatch, datetime(2026, 12, 14, 18, 45, tzinfo=JST))
        rss_secret = "SECRET_RSS_ERROR_TEXT_442"

        def boom_get(self, source, headers):
            raise RuntimeError(rss_secret)

        monkeypatch.setattr(HttpsFeed, "get", boom_get)
        out = collect.handler(EVENT_1845, _make_context())
        assert out["status"] == "INCOMPLETE" and out["results"][0]["reason"] == "UNEXPECTED"
        assert rss_secret not in repr(out) and rss_secret not in caplog.text
    assert any(
        e.get("reason") == "UNEXPECTED" and e.get("error_type") == "RuntimeError"
        for e in _raw_logs(caplog)
    )
    logs = _summary_logs(caplog)
    assert len(logs) == 1 and logs[0]["status"] in ("INCOMPLETE", "FAILED")
    assert logs[0]["reason"] == "UNEXPECTED" and logs[0]["source_id"] == src.source_id


def test_dispatch_existing_api_preserved():
    assert collect.dispatch({}, object(), ()) == {
        "status": "FAILED",
        "reason": "INVALID_EVENT",
        "results": [],
    }
