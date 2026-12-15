import socket
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import pytest
from moto import mock_aws

from pjt03.adapters.dynamo import Store, create_fixture_table
from pjt03.adapters.dynamo import test_client as fixture_client
from pjt03.adapters.feed_http import FixtureTransport, Reply
from pjt03.collection.collector import Collector
from pjt03.common.clock import JST, FixtureClock
from pjt03.common.config import LOCAL_ENDPOINT, Settings, Source, digest, load_sources

FIXTURES = Path(__file__).parent / "fixtures"


def pytest_addoption(parser):
    parser.addoption(
        "--dynamodb-local",
        action="store_true",
        help="Use a dedicated DynamoDB Local on 127.0.0.1:8000",
    )


@pytest.fixture(autouse=True)
def guard_sockets(monkeypatch, request):
    local = request.config.getoption("--dynamodb-local")
    connect = socket.socket.connect
    info = socket.getaddrinfo

    def check_connect(sock, target):
        if local and target[:2] == ("127.0.0.1", 8000):
            return connect(sock, target)
        pytest.fail("unexpected network connection")

    def check_name(host, port, *args, **kwargs):
        if local and (host, port) == ("127.0.0.1", 8000):
            return info(host, port, *args, **kwargs)
        pytest.fail("unexpected network lookup")

    monkeypatch.setattr(socket.socket, "connect", check_connect)
    monkeypatch.setattr(socket, "getaddrinfo", check_name)


@pytest.fixture
def local_reader(monkeypatch, tmp_path):
    """Connect the actual delivery probe to the loopback handler via an in-memory socket."""
    from http.client import HTTPConnection
    from io import BytesIO
    from unittest.mock import Mock

    from pjt03.daily import http, web_check
    from pjt03.entrypoints import reader
    from pjt03.reader.daily import DailyShelf

    (tmp_path / "index.html").write_text("<html><head></head></html>")
    monkeypatch.setattr(reader.LocalServer, "server_bind", lambda self: None)
    monkeypatch.setattr(reader.LocalServer, "server_activate", lambda self: None)

    monkeypatch.setattr(http._Loopback, "server_bind", lambda self: None)
    monkeypatch.setattr(http._Loopback, "server_activate", lambda self: None)

    def attach(desk):
        paths = []

        class Connection(HTTPConnection):
            def connect(self):
                assert self.host == "127.0.0.1" and self.port in (8765, 8767)
                self.sock = Mock()

            def getresponse(self):
                raw = b"".join(call.args[0] for call in self.sock.sendall.call_args_list)
                assert raw.startswith(b"GET /") and b"Authorization" not in raw
                if self.port == 8765:
                    paths.append(raw.split(b" ")[1].decode())
                sock = Mock()
                sent = BytesIO()
                sock.makefile.return_value = BytesIO(raw)
                sock.sendall.side_effect = sent.write
                service = (
                    http.server(desk, "fixture-password")
                    if self.port == 8765
                    else reader.server(DailyShelf(desk), tmp_path, self.port)
                )
                with service as listener:
                    listener.server_port = self.port
                    listener.finish_request(sock, ("127.0.0.1", 50000))
                self.sock.makefile.return_value = BytesIO(sent.getvalue())
                return super().getresponse()

        monkeypatch.setattr(web_check, "HTTPConnection", Connection)
        return paths

    return attach


@pytest.fixture
def source():
    return load_sources((FIXTURES / "sources.json").read_bytes())[0]


@pytest.fixture
def xml():
    return (FIXTURES / "boundary.xml").read_bytes()


@dataclass
class Run:
    store: Store
    source: Source
    clock: FixtureClock
    transport: FixtureTransport
    collector: Collector

    def tick(self, seconds=0):
        self.clock.advance(seconds)
        return self.collector.collect(self.source, self.clock.now())

    def state(self):
        return self.store.get("SRC#fixture", "STATE")

    def record(self, key):
        return self.store.get("SRC#fixture", "RUN#" + key)


@pytest.fixture
def make_run(source, xml, request):
    local = request.config.getoption("--dynamodb-local")
    with nullcontext() if local else mock_aws():
        client = fixture_client(LOCAL_ENDPOINT if local else None)
        owned = []

        def build(*replies, purpose="candidate", at=None, hours=(18,), interval=60, kind="rolling"):
            fake = replace(source, hours_jst=hours, min_interval_s=interval, feed_kind=kind)
            settings = Settings("local", purpose, LOCAL_ENDPOINT)
            store = Store(client, settings, test_id=uuid4() if local or purpose == "dev" else None)
            create_fixture_table(client, store.table)
            if local:
                owned.append(store.table)
            clock = FixtureClock(at or datetime(2026, 12, 29, 18, tzinfo=JST))
            transport = FixtureTransport(*(replies or (Reply(200, xml),)))
            service = Collector(
                store,
                clock,
                transport,
                activated_at=clock.now().replace(microsecond=0, second=0),
                config_hash=digest(b"fixture"),
                code_rev="test",
                dependency_hash="test",
            )
            return Run(store, fake, clock, transport, service)

        try:
            yield build
        finally:
            for name in owned:
                client.delete_table(TableName=name)
            client.close()
