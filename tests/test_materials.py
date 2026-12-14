"""Offline Moto tests for optional TTL-isolated arXiv cs.CL abstracts (F01)."""

from dataclasses import asdict, replace
from datetime import datetime, timedelta
from types import MappingProxyType
from uuid import uuid4
from xml.sax.saxutils import escape

import pytest
from moto import mock_aws

from pjt03.adapters.dynamo import Conflict, Store, create_fixture_table, unpack
from pjt03.adapters.dynamo import test_client as fixture_client
from pjt03.adapters.feed_http import FixtureTransport, HttpsFeed, Reply
from pjt03.collection.collector import Collector
from pjt03.collection.feed import RawDescription, parse_feed
from pjt03.collection.materials import (
    ALLOWED_FIXTURE_FEED_URL,
    ALLOWED_LIVE_FEED_URL,
    CAPTURE_END_MS,
    CAPTURE_START_MS,
    MATERIAL_EXPIRES_AT,
    MATERIAL_EXPIRES_AT_MS,
    MAX_MATERIAL_BYTES,
    DynamoMaterialWriter,
    MaterialAccessContext,
    MaterialAccessDenied,
    MaterialPermit,
    create_fixture_materials_table,
    extract_arxiv_abstract,
    material_id,
    materials_table_name,
    ttl_seconds,
    verify_material_access,
)
from pjt03.common.clock import JST, FixtureClock, millis
from pjt03.common.config import LOCAL_ENDPOINT, ConfigError, Settings, Source, digest, encoded
from pjt03.entrypoints.collect import dispatch

FIXTURE_LINK_BASE = "https://arxiv.example.invalid"
LIVE_LINK_BASE = "https://arxiv.org"
DEC14_PUB = "Mon, 14 Dec 2026 00:00:00 -0500"
DEC15_PUB = "Tue, 15 Dec 2026 00:00:00 -0500"
DEC27_PUB = "Sun, 27 Dec 2026 00:00:00 -0500"
DEC13_PUB = "Sun, 13 Dec 2026 00:00:00 -0500"
DEC14_18 = datetime(2026, 12, 14, 18, 0, tzinfo=JST)


class _PutItemOnlyClient:
    def __init__(self, real_client):
        self._real = real_client
        self.meta = real_client.meta
        self.put_calls: list[dict] = []
        self.unexpected_calls: list[str] = []

    def put_item(self, **kwargs):
        self.put_calls.append(kwargs)
        return self._real.put_item(**kwargs)

    def __getattr__(self, name: str):
        self.unexpected_calls.append(name)
        raise AssertionError(f"unexpected DynamoDB method: {name}")


class _SyntheticHttpsFeed(HttpsFeed):
    def __init__(self, approved: dict[str, str], *replies: Reply):
        super().__init__(approved)
        self._replies = iter(replies)
        self.requests: list[dict[str, str]] = []

    def get(self, source: Source, headers: dict[str, str]) -> Reply:
        if self.approved.get(source.policy_id) != source.fingerprint:
            raise ConfigError("SOURCE_DISABLED")
        self.requests.append(dict(headers))
        return next(self._replies)


def _arxiv_item(
    paper_id: str = "2612.00001",
    version: int = 1,
    *,
    title: str = "Synthetic Language Model Protocol",
    pub_date: str = DEC14_PUB,
    announce_type: str = "new",
    categories: tuple[str, ...] = ("cs.CL",),
    abstract: str | None = "Synthetic abstract body.",
    description_xml: str | None = None,
    link: str | None = None,
    link_base: str = FIXTURE_LINK_BASE,
    guid: str | None = None,
) -> str:
    guid_value = guid if guid is not None else f"oai:arXiv.org:{paper_id}v{version}"
    link_value = link if link is not None else f"{link_base}/abs/{paper_id}"
    if description_xml is None:
        if abstract is None:
            desc_part = ""
        else:
            desc_part = (
                f"<description>arXiv:{escape(paper_id)}v{version} "
                f"Announce Type: {escape(announce_type)} \n"
                f"Abstract: {escape(abstract)}</description>"
            )
    else:
        desc_part = description_xml
    return (
        "<item>"
        f"<title>{escape(title)}</title>"
        f"<link>{escape(link_value)}</link>"
        f'<guid isPermaLink="false">{escape(guid_value)}</guid>'
        f"<pubDate>{escape(pub_date)}</pubDate>"
        "<dc:creator>Synthetic Author</dc:creator>"
        f"<arxiv:announce_type>{escape(announce_type)}</arxiv:announce_type>"
        + "".join(f"<category>{escape(c)}</category>" for c in categories)
        + desc_part
        + "</item>"
    )


def _arxiv_rss(
    *items: str,
    pub_date: str = DEC14_PUB,
    last_build_date: str = "Mon, 14 Dec 2026 05:00:11 +0000",
    channel_link: str = f"{FIXTURE_LINK_BASE}/",
) -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0" '
        'xmlns:arxiv="http://arxiv.org/schemas/atom" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/">'
        "<channel>"
        "<title>cs.CL updates</title>"
        f"<link>{escape(channel_link)}</link>"
        f"<pubDate>{escape(pub_date)}</pubDate>"
        f"<lastBuildDate>{escape(last_build_date)}</lastBuildDate>"
        + "".join(items)
        + "</channel></rss>"
    ).encode()


def _arxiv_source(
    source: Source,
    *,
    feed_url: str = ALLOWED_FIXTURE_FEED_URL,
    source_id: str = "arxiv_cs_cl",
    reviewed_on: str = "2026-12-14",
    expires_at: int | None = None,
    feed_kind: str = "daily",
    issue_weekdays: tuple[int, ...] = (0, 1, 2, 3, 4),
) -> Source:
    return replace(
        source,
        source_id=source_id,
        feed_url=feed_url,
        reviewed_on=reviewed_on,
        expires_at=expires_at,
        feed_kind=feed_kind,
        issue_weekdays=issue_weekdays,
        hours_jst=(18,),
        min_interval_s=3600,
    )


def _permit(src: Source, *, policy_id: str = "mat-observe-cscl-v1", **overrides) -> MaterialPermit:
    return MaterialPermit(
        source_id=src.source_id,
        source_fingerprint=src.fingerprint,
        policy_id=policy_id,
        **overrides,
    )


def _create_ddb_table(client, name: str) -> None:
    client.create_table(
        TableName=name,
        KeySchema=[
            {"AttributeName": "pk", "KeyType": "HASH"},
            {"AttributeName": "sk", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[{"AttributeName": key, "AttributeType": "S"} for key in ("pk", "sk")],
        BillingMode="PAY_PER_REQUEST",
    )


def _scan_unpacked(client, table: str) -> list[dict]:
    return [unpack(row) for row in client.scan(TableName=table)["Items"]]


def _build_local_observe(
    client,
    src: Source,
    *replies: Reply,
    at: datetime = DEC14_18,
    permit: MaterialPermit | None = None,
    with_writer: bool = True,
    remaining_s=None,
):
    tid = uuid4()
    settings = Settings("local", "observe", LOCAL_ENDPOINT, False, False)
    store = Store(client, settings, test_id=tid)
    create_fixture_table(client, store.table)
    mat_table = materials_table_name(settings, test_id=tid)
    create_fixture_materials_table(client, mat_table)
    spy = _PutItemOnlyClient(client)
    writer = (
        DynamoMaterialWriter(spy, settings, permit or _permit(src), test_id=tid)
        if with_writer
        else None
    )
    clock = FixtureClock(at)
    transport = FixtureTransport(*replies)
    collector = Collector(
        store,
        clock,
        transport,
        activated_at=at.replace(second=0, microsecond=0),
        config_hash=digest(b"materials-test"),
        code_rev="test",
        dependency_hash="test",
        remaining_s=remaining_s,
        material_writer=writer,
    )
    return store, mat_table, spy, writer, clock, transport, collector


def test_default_disabled_writes_no_materials_and_preserves_source_boundary(source):
    with pytest.raises(ConfigError, match="PURPOSE_DENIED"):
        replace(source, allow_description=True)
    with pytest.raises(ConfigError, match="PURPOSE_DENIED"):
        replace(source, allow_body=True)

    secret = "ABSTRACT_SECRET_DEFAULT_OFF"
    payload = _arxiv_rss(_arxiv_item("2612.00001", 1, abstract=secret))
    with mock_aws():
        client = fixture_client()
        src = _arxiv_source(source)
        store, mat_table, spy, _, clock, transport, collector = _build_local_observe(
            client, src, Reply(200, payload), with_writer=False
        )
        out = collector.collect(src, clock.now())
        assert out.status == "DONE" and out.reason == "OK"
        assert out.counts["created"] == 1
        assert len(transport.requests) == 1
        assert spy.put_calls == []
        assert _scan_unpacked(client, mat_table) == []

        run = store.get(f"SRC#{src.source_id}", f"RUN#{out.slot_id}")
        assert "material_saved" not in run and "material_unavailable" not in run
        part = next(store.query(f"JOB#{src.source_id}#{out.slot_id}", "PART#"))
        assert "material" not in part["items"][0]
        assert secret not in repr(client.scan(TableName=store.table)["Items"])
        assert secret not in repr(out)


def test_fixture_cscl_happy_path_single_get_schema_and_no_leaks(source, capsys, caplog):
    secret_a = "SYNTH_ABSTRACT_TOKEN_ALPHA"
    secret_b = "SYNTH_ABSTRACT_TOKEN_BETA"
    raw_a = f"  {secret_a}\r\ncafe\u0301 (p < 0.05 & n > 10)  "
    expected_a = f"{secret_a}\ncaf\u00e9 (p < 0.05 & n > 10)"
    expected_b = f"{secret_b} legacy abstract."

    payload = _arxiv_rss(
        _arxiv_item("2612.00001", 1, announce_type="new", abstract=raw_a),
        _arxiv_item(
            "cs/0501001",
            2,
            announce_type="replace",
            description_xml=(
                f"<description>arXiv:cs/0501001v2 Abstract: {escape(expected_b)}</description>"
            ),
        ),
    )
    with mock_aws():
        client = fixture_client()
        src = _arxiv_source(source)
        permit = _permit(src, policy_id="mat-observe-cscl-2026")
        store, mat_table, spy, _, clock, transport, collector = _build_local_observe(
            client, src, Reply(200, payload), permit=permit
        )
        dispatched = dispatch({"scheduled_at": DEC14_18.isoformat()}, collector, (src,))
        assert dispatched["status"] == "DONE"
        row = dispatched["results"][0]
        assert row["status"] == "DONE" and row["reason"] == "OK"
        assert row["counts"] == dict(
            received=2, outside=0, held=0, duplicate=0, created=2, updated=0, known=0
        )
        assert len(transport.requests) == 1
        assert len(spy.put_calls) == 2 and spy.unexpected_calls == []
        for call in spy.put_calls:
            assert call["TableName"] == mat_table
            assert call["ConditionExpression"] == (
                "attribute_not_exists(pk) AND attribute_not_exists(sk)"
            )

        run = store.get(f"SRC#{src.source_id}", f"RUN#{row['slot_id']}")
        assert run["material_saved"] == 2 and run["material_unavailable"] == 0
        assert "material_saved" not in run["counts"]
        assert "material_unavailable" not in run["counts"]

        parts = list(store.query(f"JOB#{src.source_id}#{row['slot_id']}", "PART#"))
        items = {it["canonical_url"]: it for p in parts for it in p["items"]}
        assert len(items) == 2

        materials = {(m["pk"], m["sk"]): m for m in _scan_unpacked(client, mat_table)}
        assert len(materials) == 2
        captured_ms = millis(DEC14_18)
        assert MATERIAL_EXPIRES_AT == datetime(2027, 2, 12, 0, 0, tzinfo=JST)

        for slug, expected_text in (
            ("2612.00001", expected_a),
            ("cs/0501001", expected_b),
        ):
            url = f"{FIXTURE_LINK_BASE}/abs/{slug}"
            part_item = items[url]
            aid = part_item["article_id"]
            vid = part_item["version_id"]
            expected_mid = material_id(
                "description", expected_text, permit.policy_id, MATERIAL_EXPIRES_AT_MS
            )
            assert expected_mid == digest(
                encoded(["description", expected_text, permit.policy_id, MATERIAL_EXPIRES_AT_MS])
            )
            assert part_item["material"] == {
                "material_id": expected_mid,
                "kind": "description",
                "captured_at": captured_ms,
                "policy_id": permit.policy_id,
            }
            mat = materials[(f"ITEM#{src.source_id}#{aid}", f"INPUT#{vid}#{expected_mid}")]
            assert set(mat) == {
                "pk",
                "sk",
                "kind",
                "text",
                "policy_id",
                "captured_at",
                "expires_at",
                "ttl",
            }
            assert mat["kind"] == "description"
            assert mat["text"] == expected_text
            assert mat["policy_id"] == permit.policy_id
            assert mat["captured_at"] == captured_ms
            assert mat["expires_at"] == MATERIAL_EXPIRES_AT_MS
            assert mat["ttl"] == MATERIAL_EXPIRES_AT_MS // 1000

            meta = store.get(f"ARTICLE#{aid}", "META")
            ver = store.get(f"ARTICLE#{aid}", f"VER#{vid}")
            assert "material" not in meta and "material" not in ver

        observe_repr = repr(client.scan(TableName=store.table)["Items"])
        captured = capsys.readouterr()
        for blob in (observe_repr, repr(dispatched), captured.out, captured.err, caplog.text):
            assert secret_a not in blob and secret_b not in blob


def test_course_live_cscl_url_writes_only_put_item_and_rejects_invalid_fixture(source):
    payload = _arxiv_rss(
        _arxiv_item("2612.00010", 1, link_base=LIVE_LINK_BASE, abstract="Course live abstract."),
        channel_link=f"{LIVE_LINK_BASE}/",
    )
    with mock_aws():
        client = fixture_client()
        settings = Settings("course", "observe", None, True, False)
        _create_ddb_table(client, "pjt03-course-observe")
        _create_ddb_table(client, "pjt03-course-observe-materials")

        src = _arxiv_source(source, feed_url=ALLOWED_LIVE_FEED_URL)
        permit = _permit(src, policy_id="arxiv-cs-cl-abstract-20261214")
        spy = _PutItemOnlyClient(client)
        writer = DynamoMaterialWriter(spy, settings, permit)
        assert writer.table == "pjt03-course-observe-materials"

        with pytest.raises(ConfigError, match="PURPOSE_DENIED"):
            DynamoMaterialWriter(spy, settings, permit, test_id=uuid4())

        store = Store(client, settings)
        clock = FixtureClock(DEC14_18)
        feed = _SyntheticHttpsFeed({src.policy_id: src.fingerprint}, Reply(200, payload))
        collector = Collector(
            store,
            clock,
            feed,
            activated_at=DEC14_18,
            config_hash=digest(b"course"),
            code_rev="a" * 40,
            dependency_hash="b" * 64,
            material_writer=writer,
        )
        out = collector.collect(src, DEC14_18)
        assert out.status == "DONE" and out.reason == "OK" and out.counts["created"] == 1
        assert len(feed.requests) == 1
        assert len(spy.put_calls) == 1 and spy.unexpected_calls == []
        assert spy.put_calls[0]["TableName"] == "pjt03-course-observe-materials"
        assert len(_scan_unpacked(client, "pjt03-course-observe-materials")) == 1

        # .invalid fixture URL is refused in course env without ruining metadata.
        bad_src = _arxiv_source(
            source, source_id="arxiv_fixture_bad", feed_url=ALLOWED_FIXTURE_FEED_URL
        )
        bad_permit = _permit(bad_src)
        bad_spy = _PutItemOnlyClient(client)
        bad_writer = DynamoMaterialWriter(bad_spy, settings, bad_permit)
        bad_payload = _arxiv_rss(_arxiv_item("2612.00011", 1, abstract="Must not save."))
        bad_feed = _SyntheticHttpsFeed(
            {bad_src.policy_id: bad_src.fingerprint}, Reply(200, bad_payload)
        )
        bad_collector = Collector(
            store,
            clock,
            bad_feed,
            activated_at=DEC14_18,
            config_hash=digest(b"course"),
            code_rev="a" * 40,
            dependency_hash="b" * 64,
            material_writer=bad_writer,
        )
        bad_out = bad_collector.collect(bad_src, DEC14_18)
        assert bad_out.status == "DONE" and bad_out.counts["created"] == 1
        assert bad_spy.put_calls == []
        bad_run = store.get(f"SRC#{bad_src.source_id}", f"RUN#{bad_out.slot_id}")
        assert bad_run["material_saved"] == 0 and bad_run["material_unavailable"] == 1


def test_prefix_validation_html_rejection_and_256kib_cap(source):
    # Direct unit checks on extract_arxiv_abstract.
    assert (
        extract_arxiv_abstract(
            RawDescription("Plain abstract without prefix.", 1, False),
            paper_id="2612.00001",
            source_version="v1",
            announce_type="new",
        )
        == "Plain abstract without prefix."
    )
    assert (
        extract_arxiv_abstract(
            RawDescription("Abstract: Bare abstract prefix.", 1, False),
            paper_id="2612.00001",
            source_version="v1",
            announce_type="new",
        )
        == "Bare abstract prefix."
    )
    assert (
        extract_arxiv_abstract(
            RawDescription("A" * MAX_MATERIAL_BYTES, 1, False),
            paper_id="2612.00001",
            source_version="v1",
            announce_type="new",
        )
        == "A" * MAX_MATERIAL_BYTES
    )
    assert (
        extract_arxiv_abstract(
            RawDescription("A" * (MAX_MATERIAL_BYTES + 1), 1, False),
            paper_id="2612.00001",
            source_version="v1",
            announce_type="new",
        )
        is None
    )
    # Multi-byte UTF-8: 90,000 * 3 = 270,000 bytes > 256 KiB even though char len < 262,144.
    assert (
        extract_arxiv_abstract(
            RawDescription("あ" * 90_000, 1, False),
            paper_id="2612.00001",
            source_version="v1",
            announce_type="new",
        )
        is None
    )
    # RawDescription repr never leaks raw text.
    assert "SECRET_TEXT" not in repr(RawDescription("SECRET_TEXT", 1, False))

    # End-to-end Moto test mixing valid + every invalid description format in one RSS GET.
    exact_256k = "x" * MAX_MATERIAL_BYTES
    over_256k = "y" * (MAX_MATERIAL_BYTES + 1)
    payload = _arxiv_rss(
        # 2 valid items: plain without prefix + exact 256 KiB
        _arxiv_item("2612.00101", 1, description_xml="<description>Plain text only.</description>"),
        _arxiv_item(
            "2612.00102",
            1,
            description_xml=f"<description>arXiv:2612.00102v1 Abstract: {exact_256k}</description>",
        ),
        # 11 invalid items (must all become MATERIAL_UNAVAILABLE without ruining metadata):
        _arxiv_item("2612.00103", 1, abstract=None),  # missing <description>
        _arxiv_item(  # duplicate <description>
            "2612.00104",
            1,
            description_xml="<description>One</description><description>Two</description>",
        ),
        _arxiv_item(  # nested XML child HTML
            "2612.00105",
            1,
            description_xml="<description><p>Nested element</p></description>",
        ),
        _arxiv_item(  # nested HTML inside arXiv prefix
            "2612.00106",
            1,
            description_xml=(
                "<description>arXiv:2612.00106v1 Announce Type: new "
                "Abstract: <b>bold</b></description>"
            ),
        ),
        _arxiv_item(  # escaped HTML tags
            "2612.00107",
            1,
            abstract="<p>Escaped paragraph</p>",
        ),
        _arxiv_item(  # CDATA HTML
            "2612.00108",
            1,
            description_xml="<description><![CDATA[<script>x</script>]]></description>",
        ),
        _arxiv_item(  # mismatched paper_id
            "2612.00109",
            1,
            description_xml=(
                "<description>arXiv:2612.99999v1 Announce Type: new Abstract: Wrong ID</description>"
            ),
        ),
        _arxiv_item(  # mismatched version
            "2612.00110",
            1,
            description_xml=(
                "<description>arXiv:2612.00110v2 Announce Type: new Abstract: Wrong ver</description>"
            ),
        ),
        _arxiv_item(  # missing version / malformed arXiv header
            "2612.00111",
            1,
            description_xml="<description>arXiv:2612.00111 Abstract: Missing ver</description>",
        ),
        _arxiv_item(  # mismatched announce_type
            "2612.00112",
            1,
            announce_type="new",
            description_xml=(
                "<description>arXiv:2612.00112v1 Announce Type: replace "
                "Abstract: Wrong announce</description>"
            ),
        ),
        _arxiv_item(  # empty after prefix strip
            "2612.00113",
            1,
            description_xml=(
                "<description>arXiv:2612.00113v1 Announce Type: new \nAbstract:   </description>"
            ),
        ),
        _arxiv_item(  # > 256 KiB without truncation
            "2612.00114",
            1,
            description_xml=f"<description>arXiv:2612.00114v1 Abstract: {over_256k}</description>",
        ),
    )
    with mock_aws():
        client = fixture_client()
        src = _arxiv_source(source)
        store, mat_table, spy, _, clock, _, collector = _build_local_observe(
            client, src, Reply(200, payload)
        )
        out = collector.collect(src, clock.now())
        assert out.status == "DONE" and out.reason == "OK"
        assert out.counts["received"] == 14 and out.counts["created"] == 14
        assert len(spy.put_calls) == 2
        assert len(_scan_unpacked(client, mat_table)) == 2
        run = store.get(f"SRC#{src.source_id}", f"RUN#{out.slot_id}")
        assert run["material_saved"] == 2 and run["material_unavailable"] == 12
        parts = list(store.query(f"JOB#{src.source_id}#{out.slot_id}", "PART#"))
        items = [it for p in parts for it in p["items"]]
        assert sum("material" in it for it in items) == 2


def test_rejected_duplicates_and_outside_items_never_write(source):
    accepted = _arxiv_item("2612.00201", 1, abstract="Accepted abstract.")
    duplicate = _arxiv_item("2612.00201", 1, abstract="Duplicate different abstract.")
    outside = _arxiv_item("2612.00202", 1, pub_date=DEC13_PUB, abstract="Outside abstract.")
    held = _arxiv_item(
        "2612.00203",
        1,
        link=f"{FIXTURE_LINK_BASE}/pdf/2612.00203",
        abstract="Held abstract.",
    )
    payload = _arxiv_rss(accepted, duplicate, outside, held)

    with mock_aws():
        client = fixture_client()
        src = _arxiv_source(source)
        store, mat_table, spy, _, clock, _, collector = _build_local_observe(
            client, src, Reply(200, payload)
        )
        out = collector.collect(src, clock.now())
        assert out.status == "DONE" and out.reason == "GAP_SUSPECTED"
        assert out.counts == dict(
            received=4, outside=1, held=1, duplicate=1, created=1, updated=0, known=0
        )
        assert len(spy.put_calls) == 1
        rows = _scan_unpacked(client, mat_table)
        assert len(rows) == 1 and rows[0]["text"] == "Accepted abstract."
        run = store.get(f"SRC#{src.source_id}", f"RUN#{out.slot_id}")
        assert run["material_saved"] == 1 and run["material_unavailable"] == 0


def test_purpose_isolation_and_eligibility_refusals(source):
    src = _arxiv_source(source)
    for bad_purpose in ("dev", "candidate", "probe", "compare"):
        with pytest.raises(ConfigError, match="PURPOSE_DENIED"):
            MaterialPermit(
                source_id=src.source_id,
                source_fingerprint=src.fingerprint,
                policy_id="mat-v1",
                purpose=bad_purpose,  # type: ignore[arg-type]
            )
    with pytest.raises(ConfigError, match="PURPOSE_DENIED"):
        MaterialPermit(
            source_id=src.source_id,
            source_fingerprint=src.fingerprint,
            policy_id="mat-v1",
            kind="body",  # type: ignore[arg-type]
        )
    with pytest.raises(ConfigError):
        _permit(src, expires_at=MATERIAL_EXPIRES_AT_MS + 1)
    with pytest.raises(ConfigError):
        _permit(src, capture_start=CAPTURE_START_MS - 1)
    with pytest.raises(ConfigError):
        _permit(src, capture_end=CAPTURE_END_MS + 1)

    payload = _arxiv_rss(_arxiv_item("2612.00301", 1, abstract="Should never write."))
    for denied_purpose in ("dev", "candidate"):
        with pytest.raises(ConfigError, match="PURPOSE_DENIED"):
            parse_feed(payload, src, denied_purpose, DEC14_18, on_description=lambda *a: None)

    with mock_aws():
        client = fixture_client()
        obs_settings = Settings("local", "observe", LOCAL_ENDPOINT, False, False)
        writer = DynamoMaterialWriter(client, obs_settings, _permit(src), test_id=uuid4())

        for denied_purpose in ("dev", "candidate"):
            bad_settings = Settings("local", denied_purpose, LOCAL_ENDPOINT, False, False)
            with pytest.raises(ConfigError, match="PURPOSE_DENIED"):
                DynamoMaterialWriter(client, bad_settings, _permit(src))
            bad_store = Store(client, bad_settings, test_id=uuid4())
            with pytest.raises(ConfigError, match="PURPOSE_DENIED"):
                Collector(
                    bad_store,
                    FixtureClock(DEC14_18),
                    FixtureTransport(),
                    activated_at=DEC14_18,
                    config_hash=digest(b"x"),
                    code_rev="test",
                    dependency_hash="test",
                    material_writer=writer,
                )

        # Refusal scenarios in observe mode: 0 material writes, metadata still saved cleanly.
        non_arxiv = replace(
            source,
            source_id="non_arxiv",
            feed_url="https://news.example.invalid/feed/",
            feed_kind="rolling",
            hours_jst=(18,),
            min_interval_s=3600,
        )
        non_arxiv_rss = (
            '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
            "<title>News</title><item><title>Story</title>"
            "<link>https://news.example.invalid/a</link>"
            f"<pubDate>{DEC14_PUB}</pubDate><description>Body</description>"
            "</item></channel></rss>"
        ).encode()
        cs_ai = _arxiv_source(
            source,
            source_id="arxiv_cs_ai",
            feed_url="https://rss.arxiv.example.invalid/rss/cs.AI",
        )
        cs_combo = _arxiv_source(
            source,
            source_id="arxiv_combo",
            feed_url="https://rss.arxiv.example.invalid/rss/cs.CL+cs.AI",
        )
        other_id = _arxiv_source(source, source_id="arxiv_other")
        altered_fp = replace(src, strip_query_keys=("utm_source",))

        refusal_cases = [
            (non_arxiv, _permit(non_arxiv), non_arxiv_rss),
            (cs_ai, _permit(cs_ai), payload),
            (cs_combo, _permit(cs_combo), payload),
            (other_id, _permit(src), payload),
            (altered_fp, _permit(src), payload),
            (src, _permit(src, enabled=False), payload),
            (src, _permit(src, expires_at=millis(DEC14_18)), payload),
            (
                src,
                _permit(src),
                _arxiv_rss(
                    _arxiv_item("2612.00302", 1, pub_date=DEC14_PUB, abstract="Stale issue."),
                    pub_date=DEC13_PUB,
                ),
            ),
        ]
        for case_src, case_permit, case_payload in refusal_cases:
            store, mat_table, spy, _, clock, _, collector = _build_local_observe(
                client, case_src, Reply(200, case_payload), permit=case_permit
            )
            out = collector.collect(case_src, clock.now())
            assert out.status == "DONE" and out.counts["created"] == 1
            assert spy.put_calls == []
            assert _scan_unpacked(client, mat_table) == []
            run = store.get(f"SRC#{case_src.source_id}", f"RUN#{out.slot_id}")
            assert run["material_saved"] == 0 and run["material_unavailable"] == 1

        # Capture window upper bound: Dec 27 23:45 JST allowed; Dec 28 00:00 JST refused.
        dec27_late = datetime(2026, 12, 27, 23, 45, tzinfo=JST)
        dec27_payload = _arxiv_rss(
            _arxiv_item("2612.00399", 1, pub_date=DEC27_PUB, abstract="Final day abstract."),
            pub_date=DEC27_PUB,
            last_build_date="Sun, 27 Dec 2026 05:00:11 +0000",
        )
        store27, mat_table27, spy27, writer27, clock27, _, collector27 = _build_local_observe(
            client, src, Reply(200, dec27_payload), at=dec27_late
        )
        collector27.activated_at = datetime(2026, 12, 27, 18, 0, tzinfo=JST)
        out27 = collector27.collect(src, dec27_late)
        assert out27.status == "DONE" and out27.counts["created"] == 1
        assert len(spy27.put_calls) == 1 and len(_scan_unpacked(client, mat_table27)) == 1

        # Direct call at exact Dec 28 00:00 JST (CAPTURE_END_MS) is refused with 0 writes.
        dec28_item = next(store27.query(f"JOB#{src.source_id}#{out27.slot_id}", "PART#"))["items"][
            0
        ]
        dec28_item_clean = {k: v for k, v in dec28_item.items() if k != "material"}
        assert (
            writer27.write_description(
                settings=store27.settings,
                source=src,
                item=MappingProxyType(dec28_item_clean),
                raw_description=RawDescription("After window.", 1, False),
                channel_at=millis(datetime(2026, 12, 27, 14, 0, tzinfo=JST)),
                captured_at=CAPTURE_END_MS,
            )
            is None
        )
        assert len(spy27.put_calls) == 1


def test_same_title_changed_description_gets_distinct_material_id_preserving_prior_ref(source):
    day1 = _arxiv_rss(
        _arxiv_item("2612.00401", 1, pub_date=DEC14_PUB, abstract="First abstract version."),
        pub_date=DEC14_PUB,
    )
    day2 = _arxiv_rss(
        _arxiv_item("2612.00401", 1, pub_date=DEC14_PUB, abstract="Updated abstract text."),
        pub_date=DEC15_PUB,
        last_build_date="Tue, 15 Dec 2026 05:00:11 +0000",
    )
    with mock_aws():
        client = fixture_client()
        src = _arxiv_source(source)
        store, mat_table, spy, _, clock, _, collector = _build_local_observe(
            client, src, Reply(200, day1), Reply(200, day2)
        )
        r1 = collector.collect(src, clock.now())
        clock.advance(86400)
        r2 = collector.collect(src, clock.now())
        assert r1.status == "DONE" and r1.counts["created"] == 1
        assert r2.status == "DONE" and r2.counts["known"] == 1
        assert len(spy.put_calls) == 2

        p1 = next(store.query(f"JOB#{src.source_id}#{r1.slot_id}", "PART#"))["items"][0]
        p2 = next(store.query(f"JOB#{src.source_id}#{r2.slot_id}", "PART#"))["items"][0]
        assert p1["article_id"] == p2["article_id"]
        assert p1["version_id"] == p2["version_id"]
        assert p1["material"]["material_id"] != p2["material"]["material_id"]
        rows = _scan_unpacked(client, mat_table)
        assert len(rows) == 2
        assert {r["text"] for r in rows} == {
            "First abstract version.",
            "Updated abstract text.",
        }


def test_conditional_put_never_overwrites_or_reuses_and_ambiguous_fail_not_leaked(
    source, capsys, caplog
):
    secret = "AMBIGUOUS_FAIL_SECRET_ABSTRACT"
    item1 = _arxiv_item("2612.00501", 1, abstract=secret)
    item2 = _arxiv_item("2612.00502", 1, abstract="Second item abstract.")
    day1 = _arxiv_rss(item1, item2, pub_date=DEC14_PUB)
    day2 = _arxiv_rss(item2, pub_date=DEC15_PUB, last_build_date="Tue, 15 Dec 2026 05:00:11 +0000")

    with mock_aws():
        client = fixture_client()
        src = _arxiv_source(source)
        store, mat_table, spy, _, clock, _, collector = _build_local_observe(
            client, src, Reply(200, day1), Reply(200, day2)
        )
        orig_put = spy.put_item
        first_failed = [False]

        def ambiguous_first_put(**kwargs):
            res = orig_put(**kwargs)
            if not first_failed[0]:
                first_failed[0] = True
                # Persisted on server, then client experiences an ambiguous failure with secret text.
                raise TimeoutError(f"write timeout containing {secret}")
            return res

        spy.put_item = ambiguous_first_put  # type: ignore[method-assign]

        # Day 1: item1 suffers ambiguous fail (persisted on server, client sees error) ->
        # NOT reused in PART, counted MATERIAL_UNAVAILABLE, secret never leaked; item2 succeeds.
        r1 = dispatch({"scheduled_at": clock.now().isoformat()}, collector, (src,))["results"][0]
        assert r1["status"] == "DONE" and r1["counts"]["created"] == 2
        run1 = store.get(f"SRC#{src.source_id}", f"RUN#{r1['slot_id']}")
        assert run1["material_saved"] == 1 and run1["material_unavailable"] == 1
        p1_items = {
            it["canonical_url"]: it
            for it in next(store.query(f"JOB#{src.source_id}#{r1['slot_id']}", "PART#"))["items"]
        }
        assert "material" not in p1_items[f"{FIXTURE_LINK_BASE}/abs/2612.00501"]
        assert "material" in p1_items[f"{FIXTURE_LINK_BASE}/abs/2612.00502"]
        day1_item2_captured = p1_items[f"{FIXTURE_LINK_BASE}/abs/2612.00502"]["material"][
            "captured_at"
        ]

        captured = capsys.readouterr()
        for blob in (repr(r1), captured.out, captured.err, caplog.text):
            assert secret not in blob
        assert secret not in repr(client.scan(TableName=store.table)["Items"])

        # Day 2: item2 already exists in materials table -> ConditionalCheckFailedException ->
        # NOT overwritten (original captured_at preserved), NOT reused in Day 2 PART.
        clock.advance(86400)
        r2 = collector.collect(src, clock.now())
        assert r2.status == "DONE" and r2.counts["known"] == 1
        run2 = store.get(f"SRC#{src.source_id}", f"RUN#{r2.slot_id}")
        assert run2["material_saved"] == 0 and run2["material_unavailable"] == 1
        p2_item = next(store.query(f"JOB#{src.source_id}#{r2.slot_id}", "PART#"))["items"][0]
        assert "material" not in p2_item

        rows = {r["text"]: r for r in _scan_unpacked(client, mat_table)}
        assert rows["Second item abstract."]["captured_at"] == day1_item2_captured


def test_recovery_safe_on_partial_staging_and_staged_resume(source):
    # Part 1: Crash during staging after material PutItem succeeded for item 1, before PART saved.
    attempt1_rss = _arxiv_rss(_arxiv_item("2612.00601", 1, abstract="Crash orphan abstract."))
    attempt2_rss = _arxiv_rss(
        _arxiv_item("2612.00601", 1, abstract="Crash orphan abstract."),
        _arxiv_item("2612.00602", 1, abstract="Fresh attempt2 abstract."),
    )
    with mock_aws():
        client = fixture_client()
        src = _arxiv_source(source)
        store, mat_table, spy, _, clock, transport, collector = _build_local_observe(
            client, src, Reply(200, attempt1_rss), Reply(200, attempt2_rss)
        )
        real_commit = store.commit
        failed_part = [False]

        def fail_first_part(*rows, **kwargs):
            if not failed_part[0] and any(r["sk"].startswith("PART#") for r in rows):
                failed_part[0] = True
                raise Conflict()
            return real_commit(*rows, **kwargs)

        store.commit = fail_first_part  # type: ignore[method-assign]

        first = collector.collect(src, clock.now())
        assert first.status == "SKIPPED" and first.reason == "STORE_CONFLICT"
        run_mid = store.get(f"SRC#{src.source_id}", f"RUN#{first.slot_id}")
        assert run_mid["status"] == "CALLING" and run_mid["material_saved"] == 1

        # Wait past lease expiry (LEASE_MS = 780s); recover clears tentative material counts.
        clock.advance(900)
        rec = collector.collect(src, clock.now())
        assert rec.status == "WAITING" and rec.reason == "TEMPORARY_FAILURE"
        run_wait = store.get(f"SRC#{src.source_id}", f"RUN#{first.slot_id}")
        assert "material_saved" not in run_wait and "material_unavailable" not in run_wait

        # Wait until next retry tick (19:00 JST, >= min_interval_s=3600).
        clock.advance(2700)
        done = collector.collect(src, clock.now())
        assert done.status == "DONE" and done.reason == "OK" and done.attempt_no == 2
        assert done.counts["created"] == 2
        run_done = store.get(f"SRC#{src.source_id}", f"RUN#{done.slot_id}")
        assert run_done["material_saved"] == 1 and run_done["material_unavailable"] == 1
        assert len(transport.requests) == 2

        p2_items = {
            it["canonical_url"]: it
            for it in next(store.query(f"JOB#{src.source_id}#{done.slot_id}", "PART#2#"))["items"]
        }
        assert "material" not in p2_items[f"{FIXTURE_LINK_BASE}/abs/2612.00601"]
        assert "material" in p2_items[f"{FIXTURE_LINK_BASE}/abs/2612.00602"]
        rows = {r["text"]: r for r in _scan_unpacked(client, mat_table)}
        assert rows["Crash orphan abstract."]["captured_at"] == millis(DEC14_18)
        assert rows["Fresh attempt2 abstract."]["captured_at"] == millis(
            DEC14_18 + timedelta(hours=1)
        )

    # Part 2: TIME_SLICE pause in STAGED state resumes without re-fetching or re-writing materials.
    staged_rss = _arxiv_rss(
        _arxiv_item("2612.00611", 1, abstract="Staged abstract 1."),
        _arxiv_item("2612.00612", 1, abstract="Staged abstract 2."),
    )
    with mock_aws():
        client = fixture_client()
        src = _arxiv_source(source)
        remaining = [500.0]
        store, mat_table, spy, _, clock, transport, collector = _build_local_observe(
            client, src, Reply(200, staged_rss), remaining_s=lambda: remaining[0]
        )
        real_commit = store.commit
        paused_once = [False]

        def pause_after_first_article(*rows, **kwargs):
            real_commit(*rows, **kwargs)
            if not paused_once[0] and any(r["pk"].startswith("ARTICLE#") for r in rows):
                paused_once[0] = True
                remaining[0] = 100.0  # <= TIMEOUT_MARGIN (120s)

        store.commit = pause_after_first_article  # type: ignore[method-assign]

        paused = collector.collect(src, clock.now())
        assert paused.status == "STAGED" and paused.reason == "TIME_SLICE"
        assert len(transport.requests) == 1 and len(spy.put_calls) == 2

        remaining[0] = 500.0
        clock.advance(60)
        resumed = collector.collect(src, clock.now())
        assert resumed.status == "DONE" and resumed.reason == "OK"
        assert resumed.counts["created"] == 2 and resumed.resume_count == 1
        assert len(transport.requests) == 1 and len(spy.put_calls) == 2
        run = store.get(f"SRC#{src.source_id}", f"RUN#{resumed.slot_id}")
        assert run["material_saved"] == 2 and run["material_unavailable"] == 0
        part = next(store.query(f"JOB#{src.source_id}#{resumed.slot_id}", "PART#1#"))
        assert sum("material" in it for it in part["items"]) == 2


def test_verify_material_access_pure_helper_checks_all_gates(source):
    secret = "VERIFIED_ABSTRACT_CONTENT_999"
    payload = _arxiv_rss(_arxiv_item("2612.00701", 1, abstract=secret))
    with mock_aws():
        client = fixture_client()
        src = _arxiv_source(source)
        permit = _permit(src, policy_id="mat-policy-compare")
        store, mat_table, spy, _, clock, _, collector = _build_local_observe(
            client, src, Reply(200, payload), permit=permit
        )
        out = collector.collect(src, clock.now())
        assert out.status == "DONE"
        part_item = next(store.query(f"JOB#{src.source_id}#{out.slot_id}", "PART#"))["items"][0]
        record = _scan_unpacked(client, mat_table)[0]

    aid = part_item["article_id"]
    vid = part_item["version_id"]
    pinned_ref = part_item["material"]
    feb_ok = millis(datetime(2027, 2, 9, 10, 0, tzinfo=JST))
    valid_ctx = MaterialAccessContext(
        now_ms=feb_ok,
        measurement_started=True,
        selected_group="group_a",
        allowed_groups=frozenset({"group_a", "group_b"}),
        operation="compare_view",
        consented_operations=frozenset({"compare_view"}),
        policy_id=permit.policy_id,
        consent_active=True,
        consent_expires_at=MATERIAL_EXPIRES_AT_MS,
    )

    assert (
        verify_material_access(
            record,
            source_id=src.source_id,
            article_id=aid,
            version_id=vid,
            pinned_ref=pinned_ref,
            context=valid_ctx,
        )
        == secret
    )

    def assert_denied(rec, *, sid=src.source_id, a=aid, v=vid, ref=pinned_ref, ctx=valid_ctx, code):
        with pytest.raises(MaterialAccessDenied) as exc_info:
            verify_material_access(
                rec, source_id=sid, article_id=a, version_id=v, pinned_ref=ref, context=ctx
            )
        assert exc_info.value.reason == code
        assert secret not in str(exc_info.value)

    # Start & selection gates.
    assert_denied(
        record, ctx=replace(valid_ctx, measurement_started=False), code="MEASUREMENT_NOT_STARTED"
    )
    assert_denied(
        record, ctx=replace(valid_ctx, selected_group="group_z"), code="GROUP_NOT_SELECTED"
    )

    assert_denied(
        record,
        ctx=replace(valid_ctx, now_ms=millis(datetime(2027, 2, 8, 23, 59, tzinfo=JST))),
        code="MEASUREMENT_NOT_STARTED",
    )
    assert_denied(
        record,
        ctx=replace(
            valid_ctx, operation="model_send", consented_operations=frozenset({"model_send"})
        ),
        code="CONSENT_DENIED",
    )
    assert_denied({k: v for k, v in record.items() if k != "ttl"}, code="MATERIAL_EXPIRED")
    # Consent gates.
    omitted = asdict(valid_ctx)
    del omitted["consent_active"]
    assert_denied(record, ctx=MaterialAccessContext(**omitted), code="CONSENT_DENIED")
    for flag in (False, None, 1, "true"):
        assert_denied(record, ctx=replace(valid_ctx, consent_active=flag), code="CONSENT_DENIED")
    assert_denied(record, ctx=replace(valid_ctx, operation="model_send"), code="CONSENT_DENIED")
    assert_denied(record, ctx=replace(valid_ctx, policy_id="other-policy"), code="CONSENT_DENIED")
    assert_denied(record, ctx=replace(valid_ctx, consent_expires_at=feb_ok), code="CONSENT_DENIED")

    # Expiry gates (exact expiry and past expiry both denied; inconsistent ttl denied).
    assert_denied(
        record, ctx=replace(valid_ctx, now_ms=MATERIAL_EXPIRES_AT_MS), code="MATERIAL_EXPIRED"
    )
    assert_denied(
        record, ctx=replace(valid_ctx, now_ms=MATERIAL_EXPIRES_AT_MS + 1), code="MATERIAL_EXPIRED"
    )
    assert_denied(
        {**record, "ttl": ttl_seconds(MATERIAL_EXPIRES_AT_MS) + 1}, code="MATERIAL_EXPIRED"
    )

    # Identity gates (other source, article, version, captured_at, pk/sk).
    assert_denied(record, sid="other_source", code="IDENTITY_MISMATCH")
    assert_denied(record, a=digest(b"other-article"), code="IDENTITY_MISMATCH")
    assert_denied(record, v=digest(b"later-version"), code="IDENTITY_MISMATCH")
    assert_denied(
        record,
        ref={**pinned_ref, "captured_at": pinned_ref["captured_at"] + 1},
        code="IDENTITY_MISMATCH",
    )
    assert_denied({**record, "pk": "ITEM#other#x"}, code="IDENTITY_MISMATCH")
    assert_denied({**record, "sk": "INPUT#other#y"}, code="IDENTITY_MISMATCH")

    # Content-integrity gates (tampered text or tampered expires_at).
    assert_denied({**record, "text": secret + " tampered"}, code="INTEGRITY_MISMATCH")
    assert_denied(
        {
            **record,
            "expires_at": MATERIAL_EXPIRES_AT_MS - 1000,
            "ttl": ttl_seconds(MATERIAL_EXPIRES_AT_MS - 1000),
        },
        code="INTEGRITY_MISMATCH",
    )


def test_no_orphan_when_metadata_fits_but_reference_does_not(source, monkeypatch):
    from pjt03.collection import materials

    payload = _arxiv_rss(_arxiv_item("2612.00001", 1, abstract="Fixture data."))
    with mock_aws():
        src = _arxiv_source(source)
        store, _, spy, _, _, _, collector = _build_local_observe(
            fixture_client(), src, Reply(200, payload), permit=_permit(src)
        )
        monkeypatch.setattr(materials, "MAX_ITEM_BYTES", 1)
        row = dispatch({"scheduled_at": DEC14_18.isoformat()}, collector, (src,))["results"][0]
        assert row["status"] == "DONE" and row["counts"]["created"] == 1 and not spy.put_calls
        run = store.get(f"SRC#{src.source_id}", f"RUN#{row['slot_id']}")
        assert run["material_unavailable"] == 1
