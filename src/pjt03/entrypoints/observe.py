"""One explicitly requested local F01 observation. No cron, model or publishing paths."""

import json
import os
from contextlib import closing
from dataclasses import asdict
from pathlib import Path

from pjt03.adapters.dynamo import Store, observation_client
from pjt03.adapters.feed_http import HttpsFeed
from pjt03.administration.policy import Invalid
from pjt03.administration.registry import Registry
from pjt03.collection.collector import Collector
from pjt03.common.clock import OBSERVE_AFTER
from pjt03.common.config import LOCAL_ENDPOINT, ConfigError, Settings, digest, encoded
from pjt03.entrypoints.collect import dispatch

ROOT = Path(__file__).resolve().parents[3]
SETTINGS_PATH = ROOT / "config" / "sources.local.json"


class RegisteredFeed(HttpsFeed):
    def __init__(self, catalog, sources):
        super().__init__({s.policy_id: s.fingerprint for s in sources})
        self.catalog = catalog

    def get(self, source, headers):
        if self.approved.get(source.policy_id) != source.fingerprint:
            raise ConfigError("SOURCE_DISABLED")
        return self.catalog.fetch(source, headers)


def run_registered(store: Store, catalog: Registry, *, code_rev: str):
    if store.settings != Settings("local", "observe", LOCAL_ENDPOINT, True, True):
        raise ConfigError("PURPOSE_DENIED")
    dt = catalog.clock.now()
    when = dt.replace(minute=dt.minute // 15 * 15, second=0, microsecond=0)
    sources = catalog.registered(when)
    if not sources:
        return dict(status="SKIPPED", reason="NO_DUE_SLOT", results=[])
    service = Collector(
        store,
        catalog.clock,
        RegisteredFeed(catalog, sources),
        activated_at=OBSERVE_AFTER,
        code_rev=code_rev,
        config_hash=digest(encoded(asdict(store.settings))),
        dependency_hash=digest((ROOT / "uv.lock").read_bytes()),
    )
    return dispatch({"scheduled_at": when.isoformat()}, service, sources)


def main():
    # Never create or replace a database in a routine collection.
    try:
        settings = Settings.from_env(os.environ)
        catalog = Registry(SETTINGS_PATH)
        with closing(observation_client(settings)) as client:
            store = Store(client, settings)
            result = run_registered(
                store,
                catalog,
                code_rev=digest(
                    b"".join(p.read_bytes() for p in sorted((ROOT / "src" / "pjt03").rglob("*.py")))
                ),
            )
        print(json.dumps(result))
        return 0 if result["status"] in ("SKIPPED", "DONE") else 1
    except OSError, ConfigError, Invalid:
        print("LOCAL_OBSERVATION_DISABLED")
    except Exception:
        print("UNEXPECTED")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
