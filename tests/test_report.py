"""Offline tests for the blinded 14-day observation report (Dec 14-27, 2026 JST)."""

import contextlib
import json
import logging
import os
import stat
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

import boto3
import pytest
from botocore.config import Config
from moto import mock_aws

from pjt03.adapters.dynamo import Conflict, Store
from pjt03.adapters.feed_http import HttpsFeed, Reply
from pjt03.administration.policy import as_source, identifier
from pjt03.collection.feed import version_id
from pjt03.collection.persistence import completed_items, observed_items, resolve_gap
from pjt03.collection.report import (
    MECHANICAL_RULE_VERSION,
    build_observation_report,
    classify_item_mechanical,
)
from pjt03.collection.snapshot import manifest
from pjt03.common.clock import (
    JST,
    OBSERVE_AFTER,
    OBSERVE_START,
    OBSERVE_THROUGH,
    FixtureClock,
    millis,
    slot_id,
)
from pjt03.common.config import ConfigError, Settings, Source, digest, encoded
from pjt03.entrypoints import collect, report

ARXIV_URL = "https://rss.arxiv.org/rss/cs.CL"
ARXIV_TERMS_URL = "https://info.arxiv.org/help/api/tou.html"
ACTIVATED_JST = datetime(2026, 12, 14, 17, 36, tzinfo=JST)
PROBE_WAIT_JST = datetime(2026, 12, 14, 18, 34, tzinfo=JST)
TEST_PROFILE = "course-ro-fixture"
CODE_REV_64 = "c" * 64
DEP_HASH = "b" * 64


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch, tmp_path):
    proxies = {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}
    for key in list(os.environ):
        if key.startswith(("PJT03_", "AWS_")) or key.lower() in proxies:
            monkeypatch.delenv(key, raising=False)
    creds_file = tmp_path / "aws-credentials"
    creds_file.write_text(
        f"[{TEST_PROFILE}]\naws_access_key_id = testing\naws_secret_access_key = testing\n",
        encoding="utf-8",
    )
    for key, val in (
        ("AWS_EC2_METADATA_DISABLED", "true"),
        ("AWS_DEFAULT_REGION", "us-east-1"),
        ("AWS_SHARED_CREDENTIALS_FILE", str(creds_file)),
        ("AWS_CONFIG_FILE", str(tmp_path / "missing-config")),
        ("AWS_PROFILE", TEST_PROFILE),
    ):
        monkeypatch.setenv(key, val)


def _make_source() -> Source:
    return as_source(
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


def _write_manifest(
    path: Path,
    *,
    src: Source | None = None,
    enabled_at: int | None = None,
    probe_wait: int | None = None,
) -> tuple[Source, Path]:
    source = src or _make_source()
    raw_bytes = encoded(
        {
            "source": json.loads(encoded(asdict(source))),
            "tested": source.fingerprint,
            "enabled_at": millis(ACTIVATED_JST) if enabled_at is None else enabled_at,
            "probe_wait": millis(PROBE_WAIT_JST) if probe_wait is None else probe_wait,
        }
    )
    path.write_bytes(raw_bytes)
    return source, path


def _create_course_table(table="pjt03-course-observe") -> None:
    cfg = Config(ignore_configured_endpoint_urls=True, proxies={})
    with contextlib.closing(
        boto3.session.Session(region_name="us-east-1").client(
            "dynamodb", region_name="us-east-1", config=cfg
        )
    ) as client:
        client.create_table(
            TableName=table,
            BillingMode="PAY_PER_REQUEST",
            KeySchema=[
                {"AttributeName": "pk", "KeyType": "HASH"},
                {"AttributeName": "sk", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[{"AttributeName": k, "AttributeType": "S"} for k in ("pk", "sk")],
        )


def _mock_account_id() -> str:
    cfg = Config(ignore_configured_endpoint_urls=True, proxies={})
    with contextlib.closing(
        boto3.session.Session(region_name="us-east-1").client(
            "sts", region_name="us-east-1", config=cfg
        )
    ) as sts:
        return sts.get_caller_identity()["Account"]


def _course_store() -> Store:
    settings = Settings("course", "observe", None, False)
    cfg = Config(
        retries={"total_max_attempts": 1},
        proxies={},
        connect_timeout=2,
        read_timeout=5,
        ignore_configured_endpoint_urls=True,
    )
    client = boto3.session.Session(region_name="us-east-1").client(
        "dynamodb", region_name="us-east-1", endpoint_url=None, config=cfg
    )
    return Store(client, settings)


def _make_item(
    paper_id: str,
    title: str,
    pub_dt: datetime,
    *,
    categories: list[str] | None = None,
    ver: int = 1,
    announce_type: str = "new",
    material: dict | None = None,
) -> dict:
    url = f"https://arxiv.org/abs/{paper_id}"
    aid = digest(url.encode())
    pub_ms = millis(pub_dt)
    cats = sorted(categories or ["cs.CL"])
    sv = f"v{ver}"
    vid = version_id(aid, title, pub_ms, cats, sv)
    row: dict = {
        "article_id": aid,
        "version_id": vid,
        "canonical_url": url,
        "title": title,
        "published_at": pub_ms,
        "categories": cats,
        "source_version": sv,
        "announce_type": announce_type,
        "date_kind": "updated"
        if announce_type.startswith("replace")
        else ("cross" if announce_type == "cross" else "published"),
    }
    if material is not None:
        row["material"] = material
    return row


def _commit_done_slot(
    store: Store,
    source_id: str,
    slot_dt: datetime,
    items: list[dict],
    *,
    reason: str = "OK",
    issue_state: str = "PUBLISHED",
    attempt_no: int = 1,
    resume_count: int = 0,
    extra_counts: dict[str, int] | None = None,
    run_extra: dict | None = None,
    gap_row: dict | None = None,
) -> str:
    key = slot_id(slot_dt)
    slot_ms = millis(slot_dt)
    sorted_items = sorted(items, key=lambda x: (x["article_id"], x["version_id"]))
    url_hashes = sorted({i["article_id"] for i in sorted_items})
    parts = [{"items": sorted_items, "url_hashes": url_hashes}] if sorted_items else []
    mhash = manifest(parts)
    job_pk = f"JOB#{source_id}#{key}"
    attempt = {
        "pk": job_pk,
        "sk": f"TRY#{attempt_no}",
        "status": "SETTLED",
        "reason": "OK",
        "reserved_at": slot_ms + 1000,
        "finished_at": slot_ms + 5000,
        "part_count": len(parts),
        "manifest_hash": mhash,
    }
    counts = {
        "received": len(sorted_items),
        "outside": 0,
        "held": 0,
        "duplicate": 0,
        "created": len(sorted_items),
        "updated": 0,
        "known": 0,
    }
    if extra_counts:
        counts.update(extra_counts)
    run: dict = {
        "pk": f"SRC#{source_id}",
        "sk": f"RUN#{key}",
        "status": "DONE",
        "reason": reason,
        "issue_state": issue_state,
        "staged_attempt": attempt_no,
        "part_count": len(parts),
        "manifest_hash": mhash,
        "next_item": len(sorted_items),
        "attempt_no": attempt_no,
        "resume_count": resume_count,
        "counts": counts,
        "slot_at": slot_ms,
        "end_at": slot_ms + 86_400_000,
        "next_slot_at": slot_ms + 86_400_000,
        "fetched_at": slot_ms + 2000,
        "completed_at": slot_ms + 5000,
    }
    if run_extra:
        run.update(run_extra)
    rows: list[dict] = [run, attempt]
    for i, part in enumerate(parts):
        rows.append(
            {
                "pk": job_pk,
                "sk": f"PART#{attempt_no}#{i:06d}",
                "digest": digest(encoded(part)),
                **part,
            }
        )
    if gap_row is not None:
        rows.append(gap_row)
    store.commit(*rows)
    return key


def _commit_304_slot(
    store: Store, source_id: str, slot_dt: datetime, *, attempt_no: int = 1
) -> str:
    key = slot_id(slot_dt)
    slot_ms = millis(slot_dt)
    run = {
        "pk": f"SRC#{source_id}",
        "sk": f"RUN#{key}",
        "status": "DONE",
        "reason": "NOT_MODIFIED",
        "attempt_no": attempt_no,
        "resume_count": 0,
        "counts": {
            "received": 0,
            "outside": 0,
            "held": 0,
            "duplicate": 0,
            "created": 0,
            "updated": 0,
            "known": 0,
        },
        "slot_at": slot_ms,
        "end_at": slot_ms + 86_400_000,
        "next_slot_at": slot_ms + 86_400_000,
        "fetched_at": slot_ms + 2000,
        "completed_at": slot_ms + 3000,
    }
    store.commit(run)
    return key


def _synthetic_rss(pub_rfc: str, *entries: tuple[str, str, str, str]) -> bytes:
    items = "".join(
        f"<item><title>{escape(t)}</title><link>https://arxiv.org/abs/{escape(pid)}</link>"
        f'<guid isPermaLink="false">oai:arXiv.org:{escape(pid)}v1</guid><pubDate>{pub_rfc}</pubDate>'
        f"<dc:creator>{escape(au)}</dc:creator><arxiv:announce_type>new</arxiv:announce_type>"
        f"<category>cs.CL</category><description>arXiv:{escape(pid)}v1 Abstract: {escape(ab)}"
        "</description></item>"
        for pid, t, ab, au in entries
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0" '
        'xmlns:arxiv="http://arxiv.org/schemas/atom" xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f"<channel><title>cs.CL</title><link>https://arxiv.org/</link><pubDate>{pub_rfc}</pubDate>"
        f"<lastBuildDate>{pub_rfc}</lastBuildDate>{items}</channel></rss>"
    ).encode()


def test_cli_validation_rejects_bad_inputs_before_aws(tmp_path, monkeypatch, capsys):
    def fail_session(*args, **kwargs):
        pytest.fail("unexpected boto3 session call")

    monkeypatch.setattr(boto3.session, "Session", fail_session)
    _, manifest_path = _write_manifest(tmp_path / "manifest.json")
    out_file = tmp_path / "out.json"
    repo_root = Path(__file__).resolve().parents[1]

    # Relative manifest path
    assert report.main(["--manifest", "rel/manifest.json", "--account-id", "123456789012"]) == 1
    assert json.loads(capsys.readouterr().err)["reason"] == "CONFIG_INVALID"

    # Symlink manifest path
    sym_manifest = tmp_path / "sym-manifest.json"
    sym_manifest.symlink_to(manifest_path)
    assert report.main(["--manifest", str(sym_manifest), "--account-id", "123456789012"]) == 1
    assert json.loads(capsys.readouterr().err)["reason"] == "CONFIG_INVALID"

    # Tampered manifest format (trailing newline)
    bad_manifest = tmp_path / "bad.json"
    bad_manifest.write_bytes(manifest_path.read_bytes() + b"\n")
    assert report.main(["--manifest", str(bad_manifest), "--account-id", "123456789012"]) == 1
    assert json.loads(capsys.readouterr().err)["reason"] == "CONFIG_INVALID"

    # Bad account ID and bad region
    for bad_acc in ("12345", "12345678901a", "1234567890123"):
        assert report.main(["--manifest", str(manifest_path), "--account-id", bad_acc]) == 1
        assert json.loads(capsys.readouterr().err)["reason"] == "CONFIG_INVALID"

    assert (
        report.main(
            [
                "--manifest",
                str(manifest_path),
                "--account-id",
                "123456789012",
                "--region",
                "ap-northeast-1",
            ]
        )
        == 1
    )
    assert json.loads(capsys.readouterr().err)["reason"] == "CONFIG_INVALID"

    # Missing AWS_PROFILE
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    assert (
        report.main(
            [
                "--manifest",
                str(manifest_path),
                "--account-id",
                "123456789012",
                "--output",
                str(out_file),
            ]
        )
        == 1
    )
    assert json.loads(capsys.readouterr().err)["reason"] == "CONFIG_INVALID"
    assert not out_file.exists()

    # Output path inside repo rejected
    monkeypatch.setenv("AWS_PROFILE", TEST_PROFILE)
    inside_repo = repo_root / "should-not-exist.json"
    assert (
        report.main(
            [
                "--manifest",
                str(manifest_path),
                "--account-id",
                "123456789012",
                "--output",
                str(inside_repo),
            ]
        )
        == 1
    )
    assert json.loads(capsys.readouterr().err)["reason"] == "PURPOSE_DENIED"
    assert not inside_repo.exists()


def test_sts_mismatch_blocks_before_dynamodb_and_redacts_secrets(
    tmp_path, monkeypatch, capsys, caplog
):
    caplog.set_level(logging.INFO, logger="pjt03.entrypoints.report")
    _, manifest_path = _write_manifest(tmp_path / "manifest.json")

    with mock_aws():
        real_account = _mock_account_id()
        wrong_account = "999999999999" if real_account != "999999999999" else "000000000000"
        # The collector logs its source ID. Check only logs emitted by the report.
        caplog.clear()
        orig_client = boto3.session.Session.client
        created_services: list[str] = []

        def spy_client(self, service_name, *args, **kwargs):
            created_services.append(service_name)
            if service_name == "dynamodb":
                pytest.fail("DynamoDB client must not be created after STS mismatch")
            return orig_client(self, service_name, *args, **kwargs)

        monkeypatch.setattr(boto3.session.Session, "client", spy_client)
        rc = report.main(
            [
                "--manifest",
                str(manifest_path),
                "--account-id",
                wrong_account,
                "--region",
                "us-east-1",
            ],
            clock=FixtureClock(datetime(2026, 12, 14, 19, 0, tzinfo=JST)),
        )
        assert rc == 1
        assert created_services == ["sts"]
        captured = capsys.readouterr()
        assert captured.out == ""
        assert json.loads(captured.err) == {"status": "FAILED", "reason": "ACCOUNT_MISMATCH"}
        for text in (captured.out, captured.err, caplog.text):
            assert real_account not in text
            assert wrong_account not in text
            assert TEST_PROFILE not in text


def test_entrypoint_hardened_clients_closing_and_atomic_0600_output(
    tmp_path, monkeypatch, capsys, caplog
):
    caplog.set_level(logging.INFO, logger="pjt03.entrypoints.report")
    source, manifest_path = _write_manifest(tmp_path / "manifest.json")
    out_file = tmp_path / "blind-report.json"

    for k, v in (
        ("AWS_ENDPOINT_URL", "http://127.0.0.1:8000"),
        ("AWS_ENDPOINT_URL_DYNAMODB", "http://127.0.0.1:8000"),
        ("AWS_ENDPOINT_URL_STS", "http://127.0.0.1:8000"),
        ("HTTP_PROXY", "http://127.0.0.1:9999"),
        ("HTTPS_PROXY", "http://127.0.0.1:9999"),
    ):
        monkeypatch.setenv(k, v)

    with mock_aws():
        _create_course_table()
        account_id = _mock_account_id()

        # Populate one real collection run via collect.handler using synthetic arXiv RSS.
        title_secret = "SECRET_TITLE_TOKEN_701"
        abs_secret = "SECRET_ABS_TOKEN_702"
        auth_secret = "SECRET_AUTH_TOKEN_703"
        rss_bytes = _synthetic_rss(
            "Mon, 14 Dec 2026 00:00:00 -0500",
            ("2612.10001", title_secret, abs_secret, auth_secret),
            ("2612.10002", "Language Model Benchmark Evaluation", abs_secret, auth_secret),
        )

        with monkeypatch.context() as m:
            manifest_raw = manifest_path.read_text(encoding="utf-8")
            for k, v in (
                ("PJT03_ENV", "course"),
                ("PJT03_PURPOSE", "observe"),
                ("PJT03_FETCH_ENABLED", "true"),
                ("PJT03_LOCAL_OBSERVE", "false"),
                ("AWS_REGION", "us-east-1"),
                ("AWS_LAMBDA_FUNCTION_NAME", "pjt03-course-observe-collect"),
                ("PJT03_CODE_REV", CODE_REV_64),
                ("PJT03_DEPENDENCY_HASH", DEP_HASH),
                ("PJT03_OBSERVE_MANIFEST", manifest_raw),
                ("PJT03_MANIFEST_SHA256", digest(manifest_raw.encode())),
                ("AWS_ACCESS_KEY_ID", "testing"),
                ("AWS_SECRET_ACCESS_KEY", "testing"),
            ):
                m.setenv(k, v)
            m.setattr(
                HttpsFeed,
                "get",
                lambda self, src, hdrs: Reply(200, rss_bytes, {"ETag": '"e1"'}),
            )
            m.setattr(
                collect.Clock,
                "now",
                lambda self: datetime(2026, 12, 14, 9, 45, tzinfo=UTC),
            )
            res = collect.handler(
                {"scheduled_at": "2026-12-14T09:45:00Z"},
                type(
                    "Ctx",
                    (),
                    {
                        "function_name": "pjt03-course-observe-collect",
                        "get_remaining_time_in_millis": lambda self: 900_000,
                    },
                )(),
            )
            assert res["status"] == "DONE"

        # The collector logs its source ID. Check only logs emitted by the report.
        caplog.clear()
        orig_client = boto3.session.Session.client
        observed_clients: list[tuple[str, str | None, str | None, dict, int, int, int]] = []
        closed_services: list[str] = []

        def tracked_client(self, service_name, *args, **kwargs):
            client = orig_client(self, service_name, *args, **kwargs)
            cfg = client.meta.config
            observed_clients.append(
                (
                    service_name,
                    client.meta.region_name,
                    client.meta.endpoint_url,
                    dict(cfg.proxies),
                    cfg.retries["total_max_attempts"],
                    cfg.connect_timeout,
                    cfg.read_timeout,
                )
            )
            orig_close = client.close

            def tracked_close():
                closed_services.append(service_name)
                return orig_close()

            client.close = tracked_close
            return client

        monkeypatch.setattr(boto3.session.Session, "client", tracked_client)
        clock = FixtureClock(datetime(2026, 12, 14, 19, 0, tzinfo=JST))
        rc = report.main(
            [
                "--manifest",
                str(manifest_path),
                "--account-id",
                account_id,
                "--region",
                "us-east-1",
                "--output",
                str(out_file),
            ],
            clock=clock,
        )
        assert rc == 0
        assert [row[0] for row in observed_clients] == ["sts", "dynamodb"]
        assert closed_services == ["sts", "dynamodb"]
        for _, region, ep, proxies, max_att, cto, rto in observed_clients:
            assert region == "us-east-1"
            assert ep and ep.startswith("https://") and "127.0.0.1" not in ep
            assert proxies == {}
            assert max_att == 1 and (cto, rto) == (2, 5)

        assert out_file.exists()
        assert stat.S_IMODE(out_file.stat().st_mode) == 0o600
        assert not list(tmp_path.glob("*.tmp"))

        data = json.loads(out_file.read_text(encoding="utf-8"))
        assert data["blinded"] is True
        assert data["summary"]["due"] == 1
        assert data["summary"]["done"] == 1
        assert data["summary"]["not_due"] == 13
        assert data["totals"]["complete"] is False
        assert data["totals"]["confirmed_14d_distinct_candidates"] is None
        assert data["totals"]["observed_distinct_candidates"] == 2
        assert data["totals"]["material"]["mode"] == "METADATA_ONLY"
        assert data["totals"]["mechanical_estimate"]["is_f02"] is False
        assert data["totals"]["mechanical_estimate"]["f02_status"] == "NOT_F02"
        assert data["totals"]["mechanical_estimate"]["rule_version"] == MECHANICAL_RULE_VERSION

        day0 = data["days"][0]
        assert day0["date"] == "2026-12-14"
        assert day0["status"] == "PUBLISHED"
        assert day0["candidate_count"] == 2
        assert day0["material"]["mode"] == "METADATA_ONLY"
        assert data["days"][1]["status"] == "NO_DUE"
        assert data["days"][1]["candidate_count"] is None

        # Verify stdout mode also produces identical JSON structure
        assert (
            report.main(
                [
                    "--manifest",
                    str(manifest_path),
                    "--account-id",
                    account_id,
                ],
                clock=clock,
            )
            == 0
        )
        stdout_data = json.loads(capsys.readouterr().out)
        assert stdout_data == data

        # Verify zero leakage of titles, abstracts, authors, URLs, account IDs, or IDs
        blob = out_file.read_text(encoding="utf-8") + caplog.text
        for secret in (
            title_secret,
            abs_secret,
            auth_secret,
            account_id,
            source.source_id,
            source.policy_id,
            "2612.10001",
            "https://",
            TEST_PROFILE,
        ):
            assert secret not in blob


def test_publication_day_cutoff_dedup_states_materials_and_no_phantom_totals():
    source = _make_source()
    sid = source.source_id
    activated_at = datetime(2026, 12, 15, 17, 0, tzinfo=JST)  # Dec 14 slot is NOT_ACTIVE
    now = datetime(2026, 12, 22, 19, 0, tzinfo=JST)  # Dec 15..22 DUE, Dec 23..27 NO_DUE

    with mock_aws():
        _create_course_table()
        store = _course_store()
        try:
            # Verify spy: only query/get_item on pjt03-course-observe, never materials or ARTICLE#
            orig_get = store.client.get_item
            orig_query = store.client.query
            queried_pks: list[str] = []

            def spy_get(**kwargs):
                assert kwargs["TableName"] == "pjt03-course-observe"
                assert kwargs["ConsistentRead"] is True
                pk_val = kwargs["Key"]["pk"]["S"]
                assert not pk_val.startswith(("ARTICLE#", "ITEM#"))
                queried_pks.append(pk_val)
                return orig_get(**kwargs)

            def spy_query(**kwargs):
                assert kwargs["TableName"] == "pjt03-course-observe"
                assert kwargs["ConsistentRead"] is True
                pk_val = kwargs["ExpressionAttributeValues"][":pk"]["S"]
                assert not pk_val.startswith(("ARTICLE#", "ITEM#"))
                queried_pks.append(pk_val)
                return orig_query(**kwargs)

            # Dec 15 (Tue): PUBLISHED, 3 distinct articles + 1 outside-day boundary check + material dedup
            mat_a = {
                "material_id": digest(b"mat-a"),
                "kind": "description",
                "captured_at": millis(datetime(2026, 12, 15, 18, 1, tzinfo=JST)),
                "policy_id": source.policy_id,
            }
            mat_b = {
                "material_id": digest(b"mat-b"),
                "kind": "description",
                "captured_at": millis(datetime(2026, 12, 15, 18, 1, tzinfo=JST)),
                "policy_id": source.policy_id,
            }
            # 2026-12-14 18:00:01 JST -> Dec 15 pub day
            i1 = _make_item(
                "2612.20001",
                "Language Model Agent Benchmarks",
                datetime(2026, 12, 14, 18, 0, 1, tzinfo=JST),
                material=mat_a,
            )
            # 2026-12-15 18:00:00 JST -> Dec 15 pub day (inclusive)
            i2 = _make_item(
                "2612.20002",
                "Ancient Sanskrit Morphology Survey",
                datetime(2026, 12, 15, 18, 0, 0, tzinfo=JST),
                material=mat_b,
            )
            # 2026-12-15 18:00:01 JST -> Dec 16 pub day (exclusive of Dec 15!)
            i3 = _make_item(
                "2612.20003",
                "A General Corpus Study",
                datetime(2026, 12, 15, 18, 0, 1, tzinfo=JST),
            )
            _commit_done_slot(
                store,
                sid,
                datetime(2026, 12, 15, 18, tzinfo=JST),
                [i1, i2, i3],
                issue_state="PUBLISHED",
                attempt_no=2,
                resume_count=1,
                run_extra={"material_saved": 2, "material_unavailable": 1},
            )

            # Dec 16 (Wed): Re-announces 2612.20001 v1 (same pub day Dec 15 + same material version -> deduped!)
            # and adds 2612.20004 (new on Dec 16) + 2612.20001 v2 on Dec 16 pub day (same aid across 2 days)
            i1_dup_same_ver = _make_item(
                "2612.20001",
                "Language Model Agent Benchmarks",
                datetime(2026, 12, 14, 18, 0, 1, tzinfo=JST),
                material=mat_a,
            )
            i1_v2_dec16 = _make_item(
                "2612.20001",
                "Language Model Agent Benchmarks v2",
                datetime(2026, 12, 16, 14, 0, 0, tzinfo=JST),
                ver=2,
                announce_type="replace",
            )
            i4 = _make_item(
                "2612.20004",
                "LLM Reasoning Evaluation",
                datetime(2026, 12, 16, 10, 0, 0, tzinfo=JST),
            )
            _commit_done_slot(
                store,
                sid,
                datetime(2026, 12, 16, 18, tzinfo=JST),
                [i1_dup_same_ver, i1_v2_dec16, i4],
                run_extra={"material_saved": 1, "material_unavailable": 2},
                issue_state="PUBLISHED",
            )

            # Dec 17 (Thu): 304 NOT_MODIFIED -> must not re-add Dec 16's articles!
            _commit_304_slot(store, sid, datetime(2026, 12, 17, 18, tzinfo=JST))

            # Dec 18 (Fri): EMPTY (confirmed 0!)
            _commit_done_slot(
                store,
                sid,
                datetime(2026, 12, 18, 18, tzinfo=JST),
                [],
                issue_state="EMPTY",
            )

            # Dec 19 (Sat): OFF_DAY (confirmed 0!)
            _commit_done_slot(
                store,
                sid,
                datetime(2026, 12, 19, 18, tzinfo=JST),
                [],
                issue_state="OFF_DAY",
            )

            # Dec 20 (Sun): DONE with GAP_SUSPECTED + OPEN GAP + 1 unexpected article
            sat_item = _make_item(
                "2612.20005",
                "Unexpected Weekend Reasoning Paper",
                datetime(2026, 12, 20, 12, 0, 0, tzinfo=JST),
            )
            sun_slot = datetime(2026, 12, 20, 18, tzinfo=JST)
            sun_key = slot_id(sun_slot)
            _commit_done_slot(
                store,
                sid,
                sun_slot,
                [sat_item],
                reason="GAP_SUSPECTED",
                issue_state="GAP_SUSPECTED",
                gap_row={
                    "pk": f"SRC#{sid}",
                    "sk": f"GAP#{sun_key}",
                    "from_at": millis(sun_slot - timedelta(days=1)),
                    "to_at": millis(sun_slot),
                    "reason": "GAP_SUSPECTED",
                    "status": "OPEN",
                },
            )

            # Dec 21 (Mon): FAILED (RETRY_LIMIT)
            mon_slot = datetime(2026, 12, 21, 18, tzinfo=JST)
            store.commit(
                {
                    "pk": f"SRC#{sid}",
                    "sk": f"RUN#{slot_id(mon_slot)}",
                    "status": "FAILED",
                    "reason": "RETRY_LIMIT",
                    "attempt_no": 3,
                    "resume_count": 2,
                    "slot_at": millis(mon_slot),
                    "end_at": millis(mon_slot + timedelta(days=1)),
                    "next_slot_at": millis(mon_slot + timedelta(days=1)),
                }
            )

            # Dec 22 (Tue): PENDING (STAGED with unconfirmed PART -> must NOT be counted!)
            tue_slot = datetime(2026, 12, 22, 18, tzinfo=JST)
            tue_key = slot_id(tue_slot)
            staged_item = _make_item(
                "2612.20099",
                "Unconfirmed Staged Paper",
                datetime(2026, 12, 22, 12, 0, 0, tzinfo=JST),
            )
            staged_part = {"items": [staged_item], "url_hashes": [staged_item["article_id"]]}
            store.commit(
                {
                    "pk": f"SRC#{sid}",
                    "sk": f"RUN#{tue_key}",
                    "status": "STAGED",
                    "reason": "TIME_SLICE",
                    "attempt_no": 1,
                    "resume_count": 0,
                    "staged_attempt": 1,
                    "part_count": 1,
                    "manifest_hash": manifest([staged_part]),
                    "next_item": 0,
                    "slot_at": millis(tue_slot),
                    "end_at": millis(tue_slot + timedelta(days=1)),
                    "next_slot_at": millis(tue_slot + timedelta(days=1)),
                },
                {
                    "pk": f"JOB#{sid}#{tue_key}",
                    "sk": "TRY#1",
                    "status": "SETTLED",
                    "reason": "OK",
                    "part_count": 1,
                    "manifest_hash": manifest([staged_part]),
                },
                {
                    "pk": f"JOB#{sid}#{tue_key}",
                    "sk": "PART#1#000000",
                    "digest": digest(encoded(staged_part)),
                    **staged_part,
                },
            )

            # STATE row
            store.commit(
                {
                    "pk": f"SRC#{sid}",
                    "sk": "STATE",
                    "blocked": False,
                    "last_success_slot": sun_key,
                    "last_success_at": millis(sun_slot + timedelta(seconds=2)),
                    "unobserved_since": millis(mon_slot),
                }
            )

            store.client.get_item = spy_get
            store.client.query = spy_query

            rep = build_observation_report(store, source, activated_at, now)

            assert queried_pks and all(p.startswith(("SRC#", "JOB#")) for p in queried_pks)

            by_date = {d["date"]: d for d in rep["days"]}
            assert len(by_date) == 14

            # Dec 14: NOT_ACTIVE
            assert by_date["2026-12-14"]["status"] == "NOT_ACTIVE"
            assert by_date["2026-12-14"]["candidate_count"] is None
            assert by_date["2026-12-14"]["observed_candidates"] is None

            # Dec 15: i1 + i2 (i3 went to Dec 16; i1_dup_same_ver deduped)
            d15 = by_date["2026-12-15"]
            assert d15["status"] == "PUBLISHED"
            assert d15["complete"] is True
            assert d15["candidate_count"] == 2
            assert d15["material"]["saved_by_version"] == 2
            assert d15["material"]["by_kind"] == {"description": 2}
            assert d15["material"]["unavailable"] == 1
            assert d15["mechanical_estimate"] == {
                "relevant": 1,
                "likely_out": 1,
                "unknown": 0,
            }

            # Dec 16: i3 + i1_v2_dec16 + i4 -> 3 distinct article_ids
            d16 = by_date["2026-12-16"]
            assert d16["status"] == "PUBLISHED"
            assert d16["candidate_count"] == 3
            assert d16["mechanical_estimate"] == {
                "relevant": 2,
                "likely_out": 0,
                "unknown": 1,
            }

            # Dec 17: 304 NOT_MODIFIED (0 new, no phantom copy from Dec 16)
            assert by_date["2026-12-17"]["status"] == "NOT_MODIFIED"
            assert by_date["2026-12-17"]["http_304"] is True
            assert by_date["2026-12-17"]["candidate_count"] is None
            assert by_date["2026-12-17"]["complete"] is False

            # Dec 18: EMPTY (0) vs Dec 19: OFF_DAY (0)
            assert by_date["2026-12-18"]["status"] == "EMPTY"
            assert by_date["2026-12-18"]["candidate_count"] == 0
            assert by_date["2026-12-19"]["status"] == "OFF_DAY"
            assert by_date["2026-12-19"]["candidate_count"] == 0

            # Dec 20: GAP_OPEN -> candidate_count is None (no phantom complete total), observed=1
            d20 = by_date["2026-12-20"]
            assert d20["status"] == "GAP_OPEN"
            assert d20["gap_open"] is True
            assert d20["complete"] is False
            assert d20["candidate_count"] is None
            assert d20["observed_candidates"] == 1

            # Dec 21: FAILED -> candidate_count is None (not 0)
            assert by_date["2026-12-21"]["status"] == "FAILED"
            assert by_date["2026-12-21"]["candidate_count"] is None

            # Dec 22: PENDING (STAGED must NOT leak into counts!)
            assert by_date["2026-12-22"]["status"] == "PENDING"
            assert by_date["2026-12-22"]["candidate_count"] is None
            assert by_date["2026-12-22"]["observed_candidates"] is None

            # Dec 23..27: NO_DUE
            for day_str in ("2026-12-23", "2026-12-24", "2026-12-25", "2026-12-26", "2026-12-27"):
                assert by_date[day_str]["status"] == "NO_DUE"
                assert by_date[day_str]["candidate_count"] is None

            # Totals: complete=False, confirmed_14d_distinct_candidates=None, overall distinct=5
            # (20001, 20002, 20003, 20004, 20005 - note 20001 across Dec15+Dec16 counts once!)
            totals = rep["totals"]
            assert totals["complete"] is False
            assert totals["confirmed_14d_distinct_candidates"] is None
            assert totals["observed_distinct_candidates"] == 5
            assert totals["material"]["saved_by_version"] == 2
            assert totals["material"]["unavailable"] == 3

            # Slots are separate and carry attempt_no, resume_count, counts
            slots_by_date = {s["date"]: s for s in rep["slots"]}
            assert slots_by_date["2026-12-15"]["attempt_no"] == 2
            assert slots_by_date["2026-12-15"]["resume_count"] == 1
            assert slots_by_date["2026-12-15"]["counts"]["received"] == 3
            assert slots_by_date["2026-12-21"]["attempt_no"] == 3
            assert slots_by_date["2026-12-21"]["reason"] == "RETRY_LIMIT"
            assert slots_by_date["2026-12-22"]["status"] == "STAGED"

            # Never emit any IDs or titles
            rep_text = json.dumps(rep)
            for forbidden in (
                sid,
                source.policy_id,
                mat_a["material_id"],
                mat_b["material_id"],
                "2612.20001",
                "2612.20099",
                "Unconfirmed Staged Paper",
                "Language Model Agent Benchmarks",
            ):
                assert forbidden not in rep_text
        finally:
            store.client.close()


def test_resolved_gap_unstarted_and_full_14_day_complete_total():
    source = _make_source()
    sid = source.source_id
    activated_at = OBSERVE_START

    with mock_aws():
        _create_course_table()
        store = _course_store()
        try:
            # First verify UNSTARTED day reports None (not 0) when no runs exist
            early_rep = build_observation_report(
                store, source, activated_at, datetime(2026, 12, 14, 19, 0, tzinfo=JST)
            )
            assert early_rep["summary"]["unstarted"] == 1
            assert early_rep["days"][0]["status"] == "UNSTARTED"
            assert early_rep["days"][0]["candidate_count"] is None
            assert early_rep["totals"]["observed_distinct_candidates"] is None

            # Populate all 14 days Dec 14-27 with confirmed DONE runs (Dec 14 starts with an OPEN gap)
            for i in range(14):
                day_dt = datetime(2026, 12, 14, 18, tzinfo=JST) + timedelta(days=i)
                is_weekend = day_dt.weekday() >= 5
                items = (
                    []
                    if is_weekend
                    else [
                        _make_item(
                            f"2612.{30000 + i}",
                            f"Paper {i} on Transformer Inference",
                            day_dt - timedelta(hours=2),
                        )
                    ]
                )
                extra_gap = (
                    {
                        "pk": f"SRC#{sid}",
                        "sk": f"GAP#{slot_id(day_dt)}",
                        "from_at": millis(day_dt - timedelta(days=1)),
                        "to_at": millis(day_dt),
                        "reason": "GAP_SUSPECTED",
                        "status": "OPEN",
                    }
                    if i == 0
                    else None
                )
                _commit_done_slot(
                    store,
                    sid,
                    day_dt,
                    items,
                    reason="GAP_SUSPECTED" if i == 0 else "OK",
                    issue_state="OFF_DAY"
                    if is_weekend
                    else ("GAP_SUSPECTED" if i == 0 else "PUBLISHED"),
                    gap_row=extra_gap,
                )
            last_slot = datetime(2026, 12, 27, 18, tzinfo=JST)
            store.commit(
                {
                    "pk": f"SRC#{sid}",
                    "sk": "STATE",
                    "blocked": False,
                    "last_success_slot": slot_id(last_slot),
                    "last_success_at": millis(last_slot + timedelta(seconds=2)),
                }
            )

            after_now = datetime(2026, 12, 28, 0, 0, tzinfo=JST)
            incomplete_rep = build_observation_report(store, source, activated_at, after_now)
            assert incomplete_rep["summary"]["open_gaps"] == 1
            assert incomplete_rep["totals"]["complete"] is False
            assert incomplete_rep["totals"]["confirmed_14d_distinct_candidates"] is None
            assert incomplete_rep["totals"]["observed_distinct_candidates"] == 10

            # Resolve the Dec 14 gap -> now all 14 days are complete (10 weekday papers, 4 off-days)
            assert resolve_gap(
                store,
                sid,
                slot_id(datetime(2026, 12, 14, 18, tzinfo=JST)),
                "audit-ev-1",
                millis(datetime(2026, 12, 14, 19, 0, tzinfo=JST)),
            )
            complete_rep = build_observation_report(store, source, activated_at, after_now)
            assert complete_rep["summary"]["open_gaps"] == 0
            assert complete_rep["totals"]["complete"] is True
            assert complete_rep["totals"]["confirmed_days"] == 14
            assert complete_rep["totals"]["confirmed_14d_distinct_candidates"] == 10
            assert complete_rep["totals"]["mechanical_estimate"]["counts"] == {
                "relevant": 10,
                "likely_out": 0,
                "unknown": 0,
            }
        finally:
            store.client.close()


def test_tampered_part_and_purpose_isolation():
    source = _make_source()
    sid = source.source_id
    with mock_aws():
        _create_course_table()
        store = _course_store()
        try:
            day_dt = datetime(2026, 12, 14, 18, tzinfo=JST)
            item = _make_item("2612.40001", "Valid Paper Title", day_dt - timedelta(hours=1))
            key = _commit_done_slot(store, sid, day_dt, [item])

            # Tamper PART digest in DDB -> _read_parts must raise Conflict
            raw_part = store.get(f"JOB#{sid}#{key}", "PART#1#000000")
            raw_part["digest"] = "0" * 64
            store.commit(raw_part)

            with pytest.raises(Conflict):
                build_observation_report(store, source, OBSERVE_START, day_dt + timedelta(hours=1))

            # Non-observe or fetch_enabled store rejected with PURPOSE_DENIED
            bad_store = Store(store.client, Settings("course", "observe", None, True, False))
            with pytest.raises(ConfigError, match="PURPOSE_DENIED"):
                build_observation_report(bad_store, source, OBSERVE_START, day_dt)
        finally:
            store.client.close()


def test_mechanical_classifier_deterministic_and_not_f02():
    assert classify_item_mechanical("Evaluating LLM Agents on Benchmarks", ["cs.CL"]) == "relevant"
    assert (
        classify_item_mechanical("Shared Task Overview: Ancient Sanskrit Morphology", ["cs.CL"])
        == "likely_out"
    )
    assert classify_item_mechanical("General Linguistic Observations", ["cs.CL"]) == "unknown"
    assert (
        classify_item_mechanical("Evaluation of Ancient Sanskrit Morphology", ["cs.CL"])
        == "unknown"
    )
    assert (
        classify_item_mechanical("Neural Recordings", ["cs.CL", "q-bio.NC"], "cross")
        == "likely_out"
    )


def test_private_comparison_export_only_after_observation(tmp_path, capsys):
    from pjt03.common.clock import CANDIDATE_START

    src, path = _write_manifest(tmp_path / "manifest.json")
    records = tmp_path / "records.json"
    records.write_text(
        json.dumps(
            dict(development=[dict(canonical_url="https://arxiv.org/abs/2611.12345")], seen=[])
        )
    )
    dst = tmp_path / "result.json"
    with mock_aws():
        _create_course_table()
        store = _course_store()
        for n in range(8):
            at = OBSERVE_START + timedelta(days=n, hours=18)
            _commit_done_slot(
                store, src.source_id, at, [_make_item(f"2612.{n + 10:05d}", "Fictional title", at)]
            )
        opts = dict(
            manifest_path=str(path),
            account_id=_mock_account_id(),
            env={"AWS_PROFILE": TEST_PROFILE},
            comparison_records=str(records),
        )
        with pytest.raises(ConfigError):
            report.generate_course_report(
                **opts, clock=FixtureClock(OBSERVE_START), output_path=str(dst)
            )
        with pytest.raises(ConfigError):
            report.generate_course_report(**opts, clock=FixtureClock(CANDIDATE_START))
        from pjt03.common.config import OperationsLedger
        from pjt03.daily.harvest import HarvestError

        settings = OperationsLedger("early")
        _create_course_table(settings.table)
        early = Store(store.client, settings)
        with pytest.raises(HarvestError):
            report.generate_course_report(
                **opts, clock=FixtureClock(CANDIDATE_START), output_path=str(dst)
            )
        assert not dst.exists()
        early.commit(
            dict(pk="SETUP", sk="READY", purpose="early"),
            dict(pk="INBOX#cs.IR", sk="RUN#2026-12-16", status="DONE", paper_ids=["2612.00010"]),
            dict(pk="INBOX#cs.IR", sk="RUN#2026-12-17", status="FAILED"),
        )
        report.generate_course_report(
            **opts, clock=FixtureClock(CANDIDATE_START), output_path=str(dst)
        )
        assert len(json.loads(dst.read_text())["comparison"]) == 6
        from pjt03.daily.scope import exclusions

        result = json.loads(dst.read_text())
        assert len(exclusions(result, "candidate")["excluded_event_ids"]) == 8
        assert result["development"][-1]["canonical_url"].endswith("/2612.00010")
        assert all(not row["canonical_url"].endswith("/2612.00010") for row in result["comparison"])
        assert "Fictional title" not in dst.read_text() and not capsys.readouterr().out


@pytest.mark.parametrize("done", [False, True])
def test_read_each_source_record_set_once_and_include_unscheduled_gaps(make_run, monkeypatch, done):
    """The monitor and slot detail must describe the same reads, including old gaps."""
    r = make_run(purpose="observe", at=OBSERVE_START)
    pk = f"SRC#{r.source.source_id}"
    r.store.commit({"pk": pk, "sk": "GAP#20261213T0000Z", "status": "OPEN"})
    at = OBSERVE_START + timedelta(hours=18)
    if done:
        _commit_done_slot(r.store, r.source.source_id, at, [], issue_state="EMPTY")
    reads = []
    get, query = r.store.get, r.store.query

    def get_once(key, name):
        reads.append((key, name))
        return get(key, name)

    def query_once(key, prefix):
        reads.append((key, prefix))
        return query(key, prefix)

    monkeypatch.setattr(r.store, "get", get_once)
    monkeypatch.setattr(r.store, "query", query_once)
    result = build_observation_report(r.store, r.source, OBSERVE_START, at)
    assert sorted(name for key, name in reads if key == pk) == ["GAP#", "RUN#", "STATE"]
    job = f"JOB#{r.source.source_id}#{slot_id(at)}"
    expected = [(job, "TRY#1"), (job, "PART#1#")] if done else []
    assert [(key, name) for key, name in reads if key != pk] == expected
    assert result["summary"]["done"] == int(done)
    assert result["summary"]["open_gaps"] == 1
    assert result["totals"]["observed_distinct_candidates"] == (0 if done else None)
    assert not any(slot["gap_open"] for slot in result["slots"])


def test_multi_slot_day_keeps_unknown_count_separate_from_measured_zero(make_run):
    r = make_run(purpose="observe", at=OBSERVE_START)
    source = replace(r.source, hours_jst=(6, 18))
    early = OBSERVE_START + timedelta(hours=6)
    late = OBSERVE_START + timedelta(hours=18)
    _commit_done_slot(
        r.store,
        source.source_id,
        early,
        [],
        issue_state="EMPTY",
        run_extra={"material_saved": 0, "material_unavailable": 0},
    )
    partial = build_observation_report(r.store, source, OBSERVE_START, early)
    assert partial["days"][0]["candidate_count"] is None
    assert partial["days"][0]["status"] == "NO_DUE"
    assert partial["days"][0]["material"] == {
        "mode": "MATERIAL_REFS",
        "slot_saved": 0,
        "saved_by_version": 0,
        "by_kind": {},
        "unavailable": 0,
    }
    _commit_304_slot(r.store, source.source_id, late)
    complete = build_observation_report(r.store, source, OBSERVE_START, late)
    day = complete["days"][0]
    assert day["candidate_count"] == 0 and day["complete"]
    assert not day["http_304"] and day["status"] == "NOT_MODIFIED"
    assert "slot_saved" not in complete["totals"]["material"]
    assert "day_slot_state" not in json.dumps(complete)


@pytest.mark.parametrize(
    "counters",
    [
        {"material_saved": 0},
        {"material_unavailable": 0},
        {"material_saved": False, "material_unavailable": 0},
        {"material_saved": 1, "material_unavailable": 0},
        {"material_saved": 0, "material_unavailable": -1},
    ],
)
def test_invalid_material_counters_cannot_be_reported_as_zero(make_run, counters):
    r = make_run(purpose="observe", at=OBSERVE_START)
    at = OBSERVE_START + timedelta(hours=18)
    _commit_done_slot(r.store, r.source.source_id, at, [], run_extra=counters)
    with pytest.raises(Conflict):
        build_observation_report(r.store, r.source, OBSERVE_START, at)


@pytest.mark.parametrize(
    "published,day",
    [
        (OBSERVE_AFTER, None),
        (OBSERVE_AFTER + timedelta(milliseconds=1), "2026-12-14"),
        (OBSERVE_THROUGH, "2026-12-27"),
        (OBSERVE_THROUGH + timedelta(milliseconds=1), None),
    ],
)
def test_publication_cutoffs_are_exclusive_then_inclusive(make_run, published, day):
    r = make_run(purpose="observe", at=OBSERVE_START)
    item = _make_item("2612.40002", "Fictional time boundary", published)
    _commit_done_slot(r.store, r.source.source_id, OBSERVE_THROUGH, [item])
    if day is None:
        with pytest.raises(ConfigError, match="PURPOSE_DENIED"):
            build_observation_report(r.store, r.source, OBSERVE_START, OBSERVE_THROUGH)
        return
    result = build_observation_report(r.store, r.source, OBSERVE_START, OBSERVE_THROUGH)
    assert [d["date"] for d in result["days"] if d["observed_candidates"]] == [day]
    assert result["totals"]["observed_distinct_candidates"] == 1


@pytest.mark.parametrize("purpose", ["dev", "observe"])
def test_observed_metadata_requires_read_only_observation_context(make_run, purpose):
    r = make_run(purpose=purpose, at=OBSERVE_START)
    store = r.store
    if purpose == "observe":
        store = Store(r.store.client, Settings("course", "observe", None, True, False))
    with pytest.raises(ConfigError, match="PURPOSE_DENIED"):
        observed_items(store, r.source.source_id, slot_id(OBSERVE_START), {})


@pytest.mark.parametrize("corruption", [None, "staged_attempt", "next_item", "missing_title"])
def test_development_replay_validates_settled_records(make_run, corruption):
    r = make_run(purpose="dev", at=OBSERVE_AFTER)
    item = _make_item("2612.40003", "Fictional development input", OBSERVE_AFTER)
    extra = {}
    if corruption == "missing_title":
        del item["title"]
    elif corruption:
        # True equals 1 in Python but is not an attempt number or item count.
        extra[corruption] = True
    slot = _commit_done_slot(r.store, r.source.source_id, OBSERVE_AFTER, [item], run_extra=extra)
    if corruption is None:
        assert completed_items(r.store, r.source.source_id, slot) == [item]
    else:
        with pytest.raises(Conflict):
            completed_items(r.store, r.source.source_id, slot)
