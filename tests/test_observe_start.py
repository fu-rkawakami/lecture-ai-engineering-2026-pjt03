"""F01 local observation start preflight. Offline only (FixtureTransport + Moto)."""

import json
from datetime import datetime
from types import SimpleNamespace

import pytest

from pjt03.adapters.dynamo import unpack
from pjt03.adapters.feed_http import FixtureTransport, Reply
from pjt03.administration.policy import Invalid
from pjt03.administration.registry import Registry
from pjt03.common.clock import JST, FixtureClock
from pjt03.common.config import LOCAL_ENDPOINT, ConfigError, Settings, digest
from pjt03.entrypoints import observe

TITLE, URL = "Synthetic Observe Headline", "https://news.example.org/daily/2026-12-14-item"
ABSTRACT, BODY = "SYNTHETIC_ABSTRACT_NEVER_STORE", "SYNTHETIC_BODY_NEVER_STORE"
FORBIDDEN_KEYS = ("abstract", "body", "body_sha256", "description", "description_sha256", "raw_xml")
LEAKS = (TITLE, URL, ABSTRACT, BODY, "<rss", "<channel", "<description", "<content")
FIELDS = dict(
    name="日次テストフィード",
    feed_url="https://feeds.example.org/daily/",
    terms="https://feeds.example.org/terms",
    reviewed_on="2026-12-14",
    allow_fetch=True,
    allow_metadata=True,
    allow_model_input=False,
    min_interval_s=3600,
    hours_jst=[18],
    feed_kind="daily",
    issue_weekdays=[0, 1, 2, 3, 4],
)
XML = (
    '<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>'
    "<title>Synthetic Daily</title><pubDate>Mon, 14 Dec 2026 05:00:00 GMT</pubDate><item>"
    f"<title>{TITLE}</title><link>{URL}</link><pubDate>Mon, 14 Dec 2026 05:00:00 GMT"
    f"</pubDate><category>ai</category><description>{ABSTRACT}</description>"
    f"<content:encoded>{BODY}</content:encoded></item></channel></rss>"
).encode()


def test_a04_test_and_first_daily_observation_share_wait(tmp_path, make_run):
    clock = FixtureClock(datetime(2026, 12, 14, 17, 35, tzinfo=JST))
    transport = FixtureTransport(*(Reply(200, XML) for _ in range(3)))
    catalog = Registry(tmp_path / "sources.local.json", clock, transport)
    store = make_run(purpose="observe").store

    def do(op, sid="", fields=None):
        rev = catalog.view()["revision"]
        return catalog.command(dict(op=op, id=sid, revision=rev, fields=fields or {}))

    def scan():
        items = store.client.scan(TableName=store.table, ConsistentRead=True)["Items"]
        return sorted((unpack(x) for x in items), key=lambda r: (r["pk"], r["sk"]))

    sid = do("save", fields=FIELDS)["id"]
    probe = do("test", sid)
    assert probe["preview"] == dict(received=1, hidden=1, held=0, articles=[])
    assert len(transport.requests) == 1
    assert not any(s in json.dumps(probe, ensure_ascii=False) for s in LEAKS)
    with pytest.raises(Invalid, match="WAIT"):
        do("test", sid)
    do("enable", sid)
    with pytest.raises(ConfigError):
        observe.run_registered(store, catalog, code_rev="test")
    store.settings = Settings("local", "observe", LOCAL_ENDPOINT, True, True)
    for delta_s in (1500, 900, 900, 299):  # 18:00, 18:15, 18:30, 18:34:59 JST
        clock.advance(delta_s)
        res = observe.run_registered(store, catalog, code_rev="test")
        assert res == dict(status="SKIPPED", reason="NO_DUE_SLOT", results=[])
        assert len(transport.requests) == 1 and scan() == []
    clock.advance(601)  # 18:45:00 JST: first real quarter after 17:35 probe
    assert clock.now() == datetime(2026, 12, 14, 18, 45, tzinfo=JST)
    first = observe.run_registered(store, catalog, code_rev="test")
    (row,) = first["results"]
    assert first["status"] == "DONE" and row["status"] == "DONE" and len(transport.requests) == 2
    assert row["counts"]["received"] == 1 == row["counts"]["created"]
    assert not any(row["counts"][k] for k in ("updated", "duplicate", "known", "outside", "held"))
    assert not any(s in json.dumps(first, ensure_ascii=False) for s in LEAKS)
    assert not any(s in catalog.path.read_text() for s in LEAKS)
    (run,) = store.query(f"SRC#{sid}", "RUN#")
    assert run["sk"] == "RUN#20261214T0900Z" and run["status"] == "DONE"
    assert store.get(f"SRC#{sid}", "STATE")["last_success_slot"] == "20261214T0900Z"
    rows = scan()
    db = json.dumps(rows, ensure_ascii=False)
    assert all(x in db for x in (URL, TITLE, digest(URL.encode())))
    assert not any(f'"{k}":' in db for k in FORBIDDEN_KEYS)
    assert not any(s in db for s in (*LEAKS[2:], digest(ABSTRACT.encode()), digest(BODY.encode())))
    for delta_s in (900, 3600):  # 19:00 JST and 20:00 JST repeats
        clock.advance(delta_s)
        repeat = observe.run_registered(store, catalog, code_rev="test")
        (r0,) = repeat["results"]
        assert repeat["status"] == "DONE" and len(transport.requests) == 2 and scan() == rows
        assert r0["status"] == "DONE" and r0["reason"] == "ALREADY_DONE"


def test_observe_main_closes_plain_client_without_context_manager(monkeypatch, capsys):
    settings = Settings("local", "observe", LOCAL_ENDPOINT, True, True)
    client = SimpleNamespace(
        meta=SimpleNamespace(endpoint_url=LOCAL_ENDPOINT),
        closed=False,
        close=lambda: setattr(client, "closed", True),
    )
    assert not hasattr(client, "__enter__")

    def fake_run(store, catalog, *, code_rev):
        assert store.client is client and store.settings == settings
        assert catalog == "catalog" and code_rev
        return dict(status="DONE", results=[])

    monkeypatch.setattr(observe, "Settings", SimpleNamespace(from_env=lambda _env: settings))
    monkeypatch.setattr(observe, "Registry", lambda _path: "catalog")
    monkeypatch.setattr(observe, "observation_client", lambda s: client if s == settings else None)
    monkeypatch.setattr(observe, "run_registered", fake_run)
    assert observe.main() == 0 and client.closed
    assert json.loads(capsys.readouterr().out)["status"] == "DONE"
