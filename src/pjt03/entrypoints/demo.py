"""T01 dry run: a fresh mocked database, fixed RSS, and no network, even on reruns."""

import json
import subprocess
from datetime import datetime
from pathlib import Path

from moto import mock_aws

from pjt03.adapters.dynamo import Store, create_fixture_table, test_client
from pjt03.adapters.feed_http import FixtureTransport, Reply
from pjt03.collection.collector import Collector
from pjt03.common.clock import JST, FixtureClock
from pjt03.common.config import LOCAL_ENDPOINT, Settings, digest, load_sources
from pjt03.entrypoints.collect import dispatch

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "tests" / "fixtures"


def revision() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, stderr=subprocess.DEVNULL, text=True, timeout=2
        ).strip()
    except OSError, subprocess.SubprocessError:
        return "local-demo"


def demo() -> list[dict]:
    config = (FIXTURES / "sources.json").read_bytes()
    sources = load_sources(config)
    rss = (FIXTURES / "boundary.xml").read_bytes()
    transport = FixtureTransport(Reply(200, rss), Reply(200, rss))
    clock = FixtureClock(datetime(2026, 12, 29, 18, tzinfo=JST))
    records = []
    with mock_aws():
        store = Store(test_client(), Settings("local", "candidate", LOCAL_ENDPOINT))
        create_fixture_table(store.client, store.table)
        service = Collector(
            store,
            clock,
            transport,
            activated_at=clock.now(),
            code_rev=revision(),
            config_hash=digest(config),
            dependency_hash=digest((ROOT / "uv.lock").read_bytes()),
        )
        for label, delta in [("初回", 0), ("同じ枠の再実行", 0), ("翌日の同じRSS", 86400)]:
            clock.advance(delta)
            before = len(transport.requests)
            result = dispatch({"scheduled_at": clock.now().isoformat()}, service, sources)[
                "results"
            ][0]
            if result["status"] != "DONE":
                raise RuntimeError(result["reason"])
            calls = len(transport.requests) - before
            # A repeat returns the initial counts for audit, not newly created rows.
            records.append(
                {
                    "処理": label,
                    "模擬GET": calls,
                    "今回の新規": result["counts"]["created"] if calls else 0,
                    "判定": result["reason"],
                    "枠の確定件数": result["counts"],
                }
            )
    return records


if __name__ == "__main__":
    for row in demo():
        print(json.dumps(row, ensure_ascii=False))
