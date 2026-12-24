"""Frozen official inputs for owner-requested trials. No model output or daily writes."""

from collections import Counter

from pjt03.common.clock import millis
from pjt03.common.config import Hold, OperationsLedger, digest, encoded
from pjt03.discovery import bulletins

from . import bulletin_updates
from .manual_review import _same_version
from .replay_report import DEADLINE

TRIAL_MIN_SECONDS = 300
DEFAULT_SECONDS = 3600


def _require(ok):
    if not ok:
        raise Hold("PERMISSION_CHANGED")


def _scope(journal, collection, name):
    runs = journal.runs
    store = runs.store
    now = runs.clock.now()
    _require(store.settings == OperationsLedger("early") and journal.permit.purpose == "early")
    journal.permit.check(now, runs.grant)
    marker = store.get("SETUP", "OWNER_RUN")
    binding = store.get("SETUP", "READY")
    grant = runs.grant
    _require(marker and marker["grant"] == binding["grant"] == collection["grant"] == grant)
    day = marker["day"]
    session = marker["run_id"]
    _require(day == collection["day"] and day in marker.get("collected_days", ()))
    _require(collection["sk"] == f"RUN#{session}#COLLECTION#{day}")
    _require(store.get("OWNER_PRODUCTS", collection["sk"]) == collection)
    scope = bulletin_updates.scopes(binding, runs.day).get(name)
    _require(scope and scope["rule"]["issued"] <= millis(now))
    expiry = min(
        DEADLINE,
        marker["expires_at"],
        collection["expires_at"],
        scope["rule"]["until"] // 1000,
        journal.permit.until // 1000,
    )
    _require(now.timestamp() < expiry)
    return (
        dict(
            pk=f"REPLAY#MANUAL#{session}#{day}",
            sk="INPUT#" + name,
            grant=grant,
            snapshot=digest(encoded(collection)),
            source_key=scope["key"],
            expires_at=expiry,
        ),
        binding["revision"],
        scope["rule"]["feed"],
    )


def _extract(name, raw, collection, allow, tracked):
    """Retain only exact, permitted versions. Never store the RSS or unrelated text."""
    rows = bulletins.read(name, raw)
    found = Counter(bulletins.identity(row) for row in rows)
    wanted = {r["ref"] for r in collection["groups"][name]["items"]}
    present = set()
    if name == "gcp" and tracked:
        present = {r["checksum"] for r in bulletins.gcp_rows(raw)} & set(tracked)
    kept, conflicts, denied = [], set(), set()
    for row in rows:
        event = bulletins.identity(row)
        if event not in wanted:
            continue
        if not _same_version(collection, name, event, row):
            conflicts.add(event)
        elif not row["eligible"] or not allow(name, row, present):
            denied.add(event)
        else:
            kept.append(dict(row, facts=list(row["facts"])))
    return dict(
        rows=[r for r in kept if bulletins.identity(r) not in conflicts | denied],
        denied=sorted(denied - conflicts),
        present=sorted(present),
        duplicates=[
            sum(n - 1 for n in found.values()),
            sum(n - 1 for e, n in found.items() if e in wanted),
        ],
    )


def read(journal, collection, name, *, allow, tracked=(), reviewed_intervals=None):
    """Read one feed once per frozen run. A cache hit never grants permission to send."""
    meta, revision, endpoint = _scope(journal, collection, name)
    runs = journal.runs
    meta["tracked"] = digest(encoded(sorted(tracked)))
    saved = runs.store.get(meta["pk"], meta["sk"])
    if journal._cursor(endpoint).get("blocked"):
        raise Hold("ROUTE_BLOCKED")
    if not saved:
        interval = (reviewed_intervals or {}).get(meta["source_key"], DEFAULT_SECONDS)
        _require(type(interval) is int and interval > 0)
        if not journal.reserve_endpoint(
            endpoint, max(interval, TRIAL_MIN_SECONDS), setup_revision=revision
        ):
            raise Hold("INTERVAL")
        raw = journal.fetch_endpoint(endpoint, (endpoint,), kind="rss")
        data = _extract(name, raw, collection, allow, tracked)
        saved = dict(meta, data=data, checksum=digest(encoded([meta, data])))
        _require(len(encoded(saved)) <= 320000)
        _require(runs.clock.now().timestamp() < meta["expires_at"])
        runs.store.commit(saved, active_grant=meta["grant"], setup_revision=revision)
    _require(all(saved.get(k) == v for k, v in meta.items()))
    data = saved["data"]
    _require(saved["checksum"] == digest(encoded([meta, data])))
    _require(runs.clock.now().timestamp() < meta["expires_at"])
    present = set(data["present"])
    denied = set(data["denied"])
    for row in data["rows"]:
        event = bulletins.identity(row)
        _require(_same_version(collection, name, event, row))
        if not allow(name, row, present):
            denied.add(event)
    return dict(
        rows=[r for r in data["rows"] if bulletins.identity(r) not in denied],
        denied=denied,
        duplicates=data["duplicates"],
    )
