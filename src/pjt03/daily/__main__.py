"""python -m pjt03.daily. Only an explicit tick or schedule can fetch or spend money."""

import argparse
import json
import os
import time
from getpass import getpass
from pathlib import Path

from pjt03.adapters.dynamo import Store, create_fixture_table, test_client
from pjt03.common.clock import Clock
from pjt03.common.config import LOCAL_ENDPOINT, DailyLedger
from pjt03.daily.desk import Desk
from pjt03.daily.export import candidate_input
from pjt03.daily.http import server
from pjt03.daily.inbox import carry_forward
from pjt03.daily.jobs import tick
from pjt03.daily.policy import read_permit
from pjt03.daily.retention import expire
from pjt03.editorial.selection import ROOT, Hold


def _serve(desk):
    password = getpass("運営画面の一時パスワードを入力（英数字16文字以上） ")
    if not password.isascii() or not password.isalnum() or len(password) < 16:
        raise Hold("INVALID_PASSWORD")
    with server(desk, password) as httpd:
        print("http://127.0.0.1:8765/  運営画面は /admin （admin）", flush=True)
        httpd.serve_forever()


def _private(path):
    if not path or Path(path).resolve().is_relative_to(ROOT):
        raise Hold("PRIVATE_PATH_REQUIRED")
    return Path(path).resolve()


def _safe(result):
    fields = (
        "state",
        "reason",
        "received",
        "counts",
        "published",
        "invalid",
        "skipped",
        "partial",
        "retry_at",
    )
    return {k: result[k] for k in fields if k in result}


def scheduled(now, purpose):
    from pjt03.common.clock import JST

    at = now.astimezone(JST)
    if purpose == "candidate":
        return (at.hour >= 18 or at.hour == 0) and at.minute % 15 == 0
    return (
        (at.hour >= 18 or at.hour < 7)
        and at.minute % 15 == 0
        or (at.hour == 7 and at.minute in (0, 5, 10, 15))
    )


def schedule(store, clock, permit):
    last = None
    while True:
        now = clock.now()
        slot = int(now.timestamp()) // 60
        # Re-read at every wake-up. No catch-up calls outside a valid slot.
        if slot != last and (
            scheduled(now, permit.purpose) or now.timestamp() * 1000 >= permit.until
        ):
            last = slot
            try:
                result = _safe(tick(store, clock, permit))
            except Hold as exc:
                if exc.reason in ("PERMISSION_DENIED", "PERMISSION_CHANGED"):
                    raise
                result = dict(state="FAILED", reason=exc.reason)
            except Exception:
                result = dict(state="CHECK_REQUIRED")
            if result["state"] == "EXPIRED":
                return result
            print(json.dumps(result, ensure_ascii=False), flush=True)
        time.sleep(10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("demo").add_argument("--serve", action="store_true")
    for cmd in ("init", "tick", "schedule", "serve", "export", "revoke", "status"):
        sub = commands.add_parser(cmd)
        scopes = (
            ("daily",)
            if cmd == "serve"
            else ("candidate",)
            if cmd == "export"
            else ("candidate", "daily")
        )
        sub.add_argument("purpose", choices=scopes)
        if cmd != "revoke":
            sub.add_argument("--policy", required=True)
        if cmd == "init":
            sub.add_argument("--prior", required=True, help="外部の停止状態・次回可能時刻JSON")
        if cmd == "export":
            sub.add_argument("--out", required=True)
        if cmd == "revoke":
            sub.add_argument("--confirm-delete", action="store_true", required=True)
    args = parser.parse_args()
    if args.command == "demo":
        from pjt03.daily.demo import demo

        return demo(_serve if args.serve else None)
    clock = Clock()
    now = clock.now()
    store = Store(test_client(LOCAL_ENDPOINT), DailyLedger(args.purpose))
    if args.command == "revoke":
        binding = store.get("SETUP", "READY")
        if not binding:
            raise Hold("NOT_INITIALIZED")
        binding["revoked"] = True
        store.commit(binding)
        return dict(removed_or_redacted=expire(store, now, revoke=True))
    permit = read_permit(args.policy, args.purpose)
    if args.command == "init":
        permit.check(now)
        prior = json.loads(_private(args.prior).read_bytes())
        if (
            type(prior) is not dict
            or set(prior) != {"blocked", "active", "next_allowed_at", "retry_at"}
            or any(type(prior[k]) is not bool for k in ("blocked", "active"))
            or any(
                type(prior[k]) is not int or prior[k] < 0 for k in ("next_allowed_at", "retry_at")
            )
        ):
            raise Hold("INVALID_PRIOR")
        create_fixture_table(store.client, store.table)
        carry_forward(store, prior)
        store.commit(dict(pk="SETUP", sk="READY", purpose=args.purpose, grant=permit.grant))
        return dict(state="INITIALIZED", blocked=prior["blocked"] or prior["active"])
    binding = store.get("SETUP", "READY")
    if (
        binding.get("purpose") != args.purpose
        or binding.get("grant") != permit.grant
        or binding.get("revoked")
    ):
        raise Hold("NOT_INITIALIZED")
    if args.command == "schedule":
        return schedule(store, clock, permit)
    if args.command == "tick":
        return _safe(tick(store, clock, permit))
    permit.check(now)
    if args.command == "serve":
        _serve(Desk(store, clock, permit))
        return {}
    if args.command == "export":
        record = candidate_input(store, permit, now)
        with os.fdopen(
            os.open(_private(args.out), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
        ) as f:
            f.write(json.dumps(record, ensure_ascii=False, indent=2).encode())
        return dict(candidates=len(record["candidates"]), required=["compare", "development"])
    return dict(
        runs=[dict(day=r["day"], status=r["status"]) for r in store.query("INBOX#cs.CL", "RUN#")],
        monitoring=[
            dict(day=r["sk"], state=r["state"], published=r["published"])
            for r in store.query("MONITOR", "")
        ],
        cost=[
            dict(day=r["pk"], spent=r["spent_micro_usd"], reserved=r["reserved_micro_usd"])
            for r in _totals(store)
        ],
    )


def _totals(store):
    from datetime import timedelta

    from pjt03.common.clock import JST
    from pjt03.daily.harvest import DAILY_START

    day = DAILY_START.date()
    while day <= Clock().now().astimezone(JST).date():
        total = store.get("PROBE_DAY#" + day.isoformat(), "TOTAL")
        if total:
            yield total
        day += timedelta(days=1)


if __name__ == "__main__":
    try:
        result = main()
        print(json.dumps(result, ensure_ascii=False))
        if isinstance(result, dict) and result.get("state") in (
            "PARTIAL",
            "FAILED",
            "CONFLICT",
            "CHECK_REQUIRED",
            "EXPIRED",
        ):
            raise SystemExit(1)
    except KeyboardInterrupt:
        pass
    except Hold as exc:
        raise SystemExit(exc.reason) from None
    except Exception:
        raise SystemExit("DAILY_COMMAND_FAILED") from None
