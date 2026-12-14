"""Check one authored input. No arguments exercises all three providers offline."""

import os
import re
import sys
from contextlib import ExitStack, closing
from datetime import datetime

import boto3

from pjt03.adapters.dynamo import Store, create_fixture_table
from pjt03.adapters.dynamo import test_client as local_client
from pjt03.adapters.models import bedrock_runtime_client
from pjt03.common.clock import JST, Clock, FixtureClock
from pjt03.common.config import LOCAL_ENDPOINT, ConfigError, Settings, encoded
from pjt03.editorial.probe import INPUT_BYTE_ENVELOPE, Report, probe
from pjt03.editorial.selection import Hold
from pjt03.run_control.costs import Budget

KEYS = {"openai": "OPENAI_API_KEY", "google": "GEMINI_API_KEY"}
PROVIDERS = (*KEYS, "bedrock")
LOCAL = Settings("local", "dev", LOCAL_ENDPOINT)
USAGE = "model_probe [--init-ledger | --live openai|google|bedrock]"


def _emit(report: Report) -> int:
    print(encoded(report.public()).decode())
    return int(report.status != "OK")


def _budget(store: Store, provider: str, limit: int) -> Budget:
    return Budget(store, limit, INPUT_BYTE_ENVELOPE, 1024 if provider == "bedrock" else 4096)


def offline() -> int:
    from moto import mock_aws

    with mock_aws(), closing(local_client()) as db:
        store = Store(db, LOCAL)
        create_fixture_table(db, store.table)
        failed = 0
        for provider in PROVIDERS:
            budget = _budget(store, provider, 1_000_000)
            failed |= _emit(
                probe(provider, budget, FixtureClock(datetime(2026, 12, 14, 18, tzinfo=JST)))
            )
        return failed


def run_local(provider: str | None) -> int:
    if Settings.from_env(os.environ) != LOCAL or os.environ.get("PJT03_MATERIALS_POLICY"):
        raise ConfigError()
    with ExitStack() as stack:
        db = stack.enter_context(closing(local_client(LOCAL_ENDPOINT)))
        store = Store(db, LOCAL)
        if provider is None:
            create_fixture_table(db, store.table)
            print("LEDGER_CREATED")
            return 0
        limit = os.environ.get("PJT03_DAILY_LIMIT_MICRO_USD", "")
        if not re.fullmatch(r"[1-9][0-9]{0,11}", limit):
            raise Hold("BUDGET_BLOCKED")
        budget = _budget(store, provider, int(limit))
        auth = {}
        if provider == "bedrock":
            profile = os.environ.get("AWS_PROFILE")
            if not profile or os.environ.get("AWS_BEARER_TOKEN_BEDROCK"):
                raise ConfigError()
            session = boto3.Session(profile_name=profile)
            if getattr(session.get_credentials(), "method", None) != "sso":
                raise ConfigError()
            auth["bedrock_client"] = stack.enter_context(closing(bedrock_runtime_client(session)))
        else:
            key = os.environ.get(KEYS[provider])
            if not key or not key.isascii() or not key.isprintable() or " " in key:
                raise ConfigError()
            auth["api_key"] = key
        return _emit(probe(provider, budget, Clock(), live=True, **auth))


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        if not args:
            return offline()
        if args == ["--init-ledger"]:
            return run_local(None)
        if len(args) == 2 and args[0] == "--live" and args[1] in PROVIDERS:
            return run_local(args[1])
        print(USAGE)
        return 0 if args == ["--help"] else 2
    except ConfigError:
        print("CONFIG_INVALID")
    except Hold as exc:
        print(exc.reason)
    except Exception:
        print("PROBE_UNAVAILABLE")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
