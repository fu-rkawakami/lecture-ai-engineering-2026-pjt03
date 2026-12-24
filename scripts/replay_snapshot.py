"""Freeze paired source counts in an isolated ledger, never in the live issue queue."""

import re
from datetime import date, timedelta

from pjt03.common.clock import JST
from pjt03.common.config import OperationsLedger, digest, encoded
from pjt03.daily import early
from pjt03.discovery.bulletins import FEEDS
from pjt03.evaluation import integer, require
from pjt03.operations import runtime


def paired_counts(short, week):
    """Only copy numeric, complete pairs. Missing feeds must not turn into zeroes."""
    a, b = short["days"], week["days"]
    require(len(a) == len(b) and 1 <= len(a) <= 27)
    first = date.fromisoformat(a[0]["day"])
    require(date(2026, 12, 1) <= first)
    rows = []
    for offset, (left, right) in enumerate(zip(a, b, strict=True)):
        day = first + timedelta(days=offset)
        require(day <= early.LAST.date())
        row = {"issue": day.isoformat()}
        for window, scenario, d in (("72", short, left), ("168", week, right)):
            require(scenario["hours"] == int(window) and scenario["since"] == short["since"])
            require(d["day"] == row["issue"] and d["errors"] == [])
            counts = d["by_feed"]
            keys = ("cloud", *FEEDS)
            require(set(counts) == set(keys))
            row[window] = {k: integer(counts[k]) for k in keys}
            require(sum(row[window].values()) == integer(d["after"]) <= 10)
            require(counts["cloud"] == integer(d["before"]))
            require(d["after"] == d["before"] + integer(d["added"]))
        rows.append(row)
    return rows


def stage(store, clock, baseline_sha256, short, week):
    """A content-addressed, create-only checkpoint. No alias, approval or article writes."""
    require(store.settings == OperationsLedger("early"))
    require(re.fullmatch("[0-9a-f]{64}", baseline_sha256))
    rows = paired_counts(short, week)
    now = clock.now()
    require(early.START <= now < early.STOP)
    require(rows[-1]["issue"] <= now.astimezone(JST).date().isoformat())
    require(short["since"] == "2026-12-01")
    permit = runtime.active(store, now)
    binding = store.get("SETUP", "READY")
    require(
        binding["grant"] == permit.grant
        and not binding.get("paused")
        and not binding.get("revoked")
    )
    content = dict(
        kind="bulletin-estimate-v1", baseline=baseline_sha256, since=short["since"], rows=rows
    )
    pk, sk = "REPLAY#SUPPLY", digest(encoded(content))
    expected = dict(
        pk=pk,
        sk=sk,
        grant=permit.grant,
        expires_at=min(permit.until // 1000, int(early.STOP.timestamp())),
        **content,
    )
    if not store.get(pk, sk):
        permit.check(clock.now())
        store.commit(dict(expected), active_grant=permit.grant, setup_revision=binding["revision"])
    require(store.get(pk, sk) == dict(expected, revision=1))
    permit.check(clock.now())
    return sk
