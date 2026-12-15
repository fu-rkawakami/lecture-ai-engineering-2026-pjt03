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
from pjt03.daily.export import candidate_input, operations_input, rehearsal_input
from pjt03.daily.http import server
from pjt03.daily.inbox import PK, accepted_grants, carry_forward
from pjt03.daily.jobs import tick
from pjt03.daily.policy import read_permit
from pjt03.daily.recovery import resolve
from pjt03.daily.retention import expire
from pjt03.daily.scope import coverage, exclusions, renew, setup
from pjt03.editorial.selection import ROOT, Hold
from pjt03.evaluation.__main__ import reject, unique


def _serve(desk, *, next_reader=True):
    password = getpass("運営画面の一時パスワードを入力（英数字16文字以上） ")
    if not password.isascii() or not password.isalnum() or len(password) < 16:
        raise Hold("INVALID_PASSWORD")
    with server(desk, password) as httpd:
        if not next_reader:
            print(f"http://127.0.0.1:{httpd.server_port}/  運営画面は /admin （admin）", flush=True)
            httpd.serve_forever()
            return

        from threading import Thread

        from pjt03.daily.web_check import READER_PORT
        from pjt03.entrypoints.reader import server as reader_server
        from pjt03.reader.daily import DailyShelf

        with reader_server(DailyShelf(desk), ROOT / "web/out", READER_PORT) as reader:
            worker = Thread(target=reader.serve_forever, daemon=True)
            worker.start()
            print(
                f"記事 http://127.0.0.1:{reader.server_port}/　運営 http://127.0.0.1:{httpd.server_port}/admin （admin）",
                flush=True,
            )
            try:
                httpd.serve_forever()
            finally:
                reader.shutdown()
                worker.join()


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
        "forecast_micro_usd",
        "max_micro_usd",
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


def _read(path):
    return json.loads(_private(path).read_bytes(), object_pairs_hook=unique, parse_constant=reject)


def _write(path, record):
    with os.fdopen(os.open(_private(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(json.dumps(record, ensure_ascii=False, indent=2).encode())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    preview = commands.add_parser("demo").add_mutually_exclusive_group()
    preview.add_argument("--serve", action="store_true")
    preview.add_argument("--reader", action="store_true")
    for cmd in (
        "exclusions",
        "renew",
        "resolve",
        "init",
        "tick",
        "schedule",
        "serve",
        "export",
        "revoke",
        "status",
    ):
        sub = commands.add_parser(cmd)
        scopes = ("daily", "rehearsal") if cmd == "serve" else ("candidate", "rehearsal", "daily")
        sub.add_argument("purpose", choices=scopes)
        if cmd in ("exclusions", "init", "renew"):
            sub.add_argument("--records", required=True)
        if cmd == "renew":
            sub.add_argument("--previous", required=True)
        if cmd == "resolve":
            sub.add_argument("--receipt", required=True)
        if cmd not in ("revoke", "resolve", "exclusions"):
            sub.add_argument("--policy", required=True)
        if cmd == "init":
            sub.add_argument("--prior", required=True, help="外部の停止状態・次回可能時刻JSON")
        if cmd in ("export", "exclusions"):
            sub.add_argument("--out", required=True)
        if cmd == "revoke":
            sub.add_argument("--confirm-delete", action="store_true", required=True)
    args = parser.parse_args()
    if args.command == "demo":
        from pjt03.daily.demo import demo

        if args.reader:
            return demo(_serve)
        return demo((lambda desk: _serve(desk, next_reader=False)) if args.serve else None)
    if args.command == "exclusions":
        record = exclusions(_read(args.records), args.purpose)
        _write(args.out, record)
        return dict(count=len(record["excluded_event_ids"]), sha256=record["sha256"])
    clock = Clock()
    now = clock.now()
    store = Store(test_client(LOCAL_ENDPOINT), DailyLedger(args.purpose))
    if args.command == "resolve":
        return resolve(store, now, _read(args.receipt))
    if args.command == "revoke":
        binding = store.get("SETUP", "READY")
        if not binding:
            raise Hold("NOT_INITIALIZED")
        if not binding.get("revoked"):
            binding["revoked"] = True
            store.commit(binding)
        return dict(removed_or_redacted=expire(store, now, revoke=True))
    permit = read_permit(args.policy, args.purpose)
    if args.command == "renew":
        return renew(store, args.previous, permit, _read(args.records), now)
    if args.command == "init":
        binding = setup(permit, _read(args.records), now)
        prior = _read(args.prior)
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
        store.commit(binding)
        return dict(
            state="INITIALIZED",
            grant=permit.grant,
            count=binding["count"],
            blocked=prior["blocked"] or prior["active"],
        )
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
        export = {
            "daily": operations_input,
            "rehearsal": rehearsal_input,
            "candidate": candidate_input,
        }
        record = export[args.purpose](store, permit, now)
        permit.check(clock.now())
        accepted_grants(store, permit.grant)
        _write(args.out, record)
        if args.purpose == "rehearsal":
            return dict(count=len(record["rehearsal"]))
        if args.purpose == "daily":
            return dict(
                days=len(record["operations"]["days"]), charges=len(record["operations"]["charges"])
            )
        return dict(
            candidates=len(record["candidates"]),
            complete=record["coverage"]["complete"],
            required=["compare", "development"],
        )
    source = store.get(PK, "STATE")
    return dict(
        grant=permit.grant,
        until=permit.until,
        coverage=coverage(store, permit, now) if args.purpose == "candidate" else None,
        source={
            k: source.get(k)
            for k in ("blocked", "blocked_reason", "revision", "next_allowed_at", "lease_until")
        },
        stops=[
            {k: r.get(k) for k in ("sk", "revision", "reason", "retry_at", "stopped")}
            for r in store.query("PROBE_STOP", "")
        ],
        pending=[
            dict(
                day=n["sk"],
                attempt=a["sk"],
                stage=a["stage"],
                revision=a["revision"],
                status=a["status"],
            )
            for n in store.query("NIGHT", "")
            for a in store.query("PROBE#" + n["sk"], "TRY#")
            if a["status"] in ("RESERVED", "UNKNOWN")
        ],
        nights=[dict(day=n["sk"], **_safe(n)) for n in store.query("NIGHT", "")],
        runs=[dict(day=r["day"], status=r["status"]) for r in store.query("INBOX#cs.CL", "RUN#")],
        monitoring=[
            dict(day=r["sk"], state=r["state"], published=r["published"], reason=r.get("reason"))
            for r in store.query("MONITOR", "")
        ],
        web_checks=[
            {k: r.get(k) for k in ("sk", "state", "at", "reason", "attempts", "last_failure")}
            for r in store.query("WEB_CHECK", "")
        ],
        cost=[
            dict(day=r["pk"], spent=r["spent_micro_usd"], reserved=r["reserved_micro_usd"])
            for r in _totals(store)
        ],
    )


def _totals(store):
    from datetime import timedelta

    from pjt03.common.clock import JST
    from pjt03.daily.harvest import EXTENDED_END

    day = EXTENDED_END.date()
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
