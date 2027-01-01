"""Daily discovery ledger. A request is never replayed after a worker disappears."""

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import date
from time import monotonic

from pjt03.adapters.dynamo import Conflict, Store
from pjt03.common.clock import JST, Clock, closed, millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.common.diagnostics import (
    emit_fetch_log,
    is_rehearsal_missing,
    record_detail,
    safe_elapsed_ms,
    trial_diagnostics,
)
from pjt03.common.rehearsal import material_end

from .parsers import citations, durability, hub
from .primary import Refused, safe_get
from .search import Recovered, Search, check_access
from .types import Hit, Invalid

CURVE = "https://durabilitycurve.com/chart/releases.json"
HUB = "https://huggingface.co/api/models?sort={}&direction=-1&limit=20"
REQUESTS = {
    "durability": {"releases": CURVE},
    "hf_hub": {sort: HUB.format(sort) for sort in ("createdAt", "trendingScore")},
    "web_search": {"ja": None, "en": None},
}


@dataclass(frozen=True)
class Policy:
    route: str
    policy_id: str
    until: int | None
    min_interval_s: int

    @property
    def fingerprint(self):
        return digest(encoded(["discovery-v1", asdict(self), REQUESTS.get(self.route)]))


@dataclass(frozen=True)
class Result:
    route: str
    slot: str
    status: str
    observed_at: int
    items: tuple[Hit, ...] = ()
    reason: str = ""
    data_through: str = ""
    new: int = 0
    corrected: int = 0
    initial: tuple[str, ...] = ()


def identity(hit):
    return digest(hit.external_id.encode())


def hit_key(hit):
    return f"HIT#{identity(hit)}#{hit.version}"


@dataclass
class Runs:
    store: Store
    clock: Clock
    day: date
    grant: str
    get: Callable = safe_get
    search: Search | None = None
    capture_records: bool = False
    records: dict | None = field(default=None, init=False, repr=False)

    def check(self):
        return check_access(self.store, self.day, self.clock.now().astimezone(JST), self.grant)

    def check_policy(self, p):
        setup = self.check()
        if (
            p.route not in REQUESTS
            or not p.policy_id
            or (p.until is not None and type(p.until) is not int)
            or closed(self.clock.now(), p.until)
            or type(p.min_interval_s) is not int
            or p.min_interval_s < 1
            or setup.get("discovery", {}).get(p.route) != p.fingerprint
        ):
            raise Hold("PERMISSION_DENIED")
        if setup["purpose"] == "early":
            plan = setup["discovery_plan"]
            if (
                p.route not in plan["routes"]
                or p.policy_id != plan.get("policy_id")
                or p.min_interval_s != plan.get("min_interval_s")
                or p.until != plan["until"]
            ):
                raise Hold("PERMISSION_DENIED")
        if p.route == "web_search":
            s = self.search
            if (
                s is None
                or s.store is not self.store
                or s.clock is not self.clock
                or s.grant != self.grant
                or s.day != self.day
                or not s.policy
                or not s.policy.authorized_limits(setup.get("web_search"))
            ):
                raise Hold("PERMISSION_DENIED")

    def partition(self, route):
        return f"DISCOVERY#{self.day}#{route}"

    def _request(self, p, slot, row):
        if p.route == "web_search":
            result = self.search(slot)
            if isinstance(result, Recovered):
                row["reason"] = result.reason
                return "", result.items
            return "", citations(result)
        endpoint = REQUESTS[p.route][slot]
        raw = self.get(endpoint, (endpoint,))
        try:
            data = json.loads(raw)
        except ValueError, TypeError, RecursionError:
            record_detail("INVALID_FORMAT")
            raise
        try:
            if p.route == "durability":
                result = durability(data)
                if self.capture_records:
                    self.records = data
                return result
            return "", hub(data, slot)
        except Invalid:
            record_detail("INVALID_FORMAT")
            raise

    def discover(self, p: Policy, slot: str) -> Result:
        self.check_policy(p)
        if slot not in REQUESTS[p.route]:
            raise Hold("PERMISSION_DENIED")
        pk = self.partition(p.route)
        sk = "RUN#" + slot
        existing = self.store.get(pk, sk)
        if existing:
            return replace(self.read(p, slot), new=0, corrected=0)
        at = millis(self.clock.now())
        stop = self.store.get("DISCOVERY_STOP", p.route) or dict(pk="DISCOVERY_STOP", sk=p.route)
        if stop.get("blocked") or at < stop.get("next_at", 0):
            return Result(p.route, slot, "HELD", at, reason="ROUTE_BLOCKED")
        cursor = self.store.get("DISCOVERY_CURSOR", p.route + "#" + slot) or dict(
            pk="DISCOVERY_CURSOR", sk=p.route + "#" + slot
        )
        if at < max(cursor.get("next_at", 0), cursor.get("last_at", 0) + p.min_interval_s * 1000):
            return Result(p.route, slot, "HELD", at, reason="INTERVAL")
        cursor.update(last_at=at, next_at=at + 1000 * p.min_interval_s)
        row = dict(
            pk=pk,
            sk=sk,
            status="RUNNING",
            observed_at=at,
            grant=self.grant,
            policy_id=p.policy_id,
            policy=p.fingerprint,
            until=p.until,
            expires_at=material_end(p.until) // 1000,
        )
        try:
            self.store.commit(row, cursor, active_grant=self.grant)
        except Conflict:
            return Result(p.route, slot, "HELD", at, reason="RESERVATION_CONFLICT")
        self.check_policy(p)
        track = p.route in ("durability", "hf_hub")
        if not track:
            try:
                through, items = self._request(p, slot, row)
                if through < cursor.get("data_through", "") or len(items) > 2000:
                    raise Invalid()
                if through and len({i.external_id for i in items}) != len(items):
                    raise Invalid()
            except Refused as exc:
                exc.apply(stop, millis(self.clock.now()))
                self.store.commit(stop, active_grant=self.grant)
                row.update(
                    status="HELD", reason=exc.failure.reason if exc.failure else "INVALID_RESPONSE"
                )
            except Hold as exc:
                row.update(status="HELD", reason=exc.reason)
            except ValueError, RecursionError, OSError, TimeoutError:
                row.update(status="INVALID_RESPONSE", reason="INVALID_RESPONSE")
            else:
                self.check_policy(p)
                for i, hit in enumerate(items):
                    if i % 20 == 0:
                        self.check_policy(p)
                    self._save(row, slot, hit)
                row.update(status="DONE" if items else "EMPTY", data_through=through)
                cursor.update(data_through=through, success_at=at)
            self.check_policy(p)
            self.store.commit(row, cursor, active_grant=self.grant)
            return self.read(p, slot)

        with trial_diagnostics() as diag:
            started = monotonic()
            try:
                through, items = self._request(p, slot, row)
                if through < cursor.get("data_through", "") or len(items) > 2000:
                    record_detail("INVALID_FORMAT")
                    raise Invalid()
                if through and len({i.external_id for i in items}) != len(items):
                    record_detail("INVALID_FORMAT")
                    raise Invalid()
            except Refused as exc:
                if not is_rehearsal_missing():
                    record_detail("HTTP_STATUS")
                exc.apply(stop, millis(self.clock.now()))
                self.store.commit(stop, active_grant=self.grant)
                row.update(
                    status="HELD", reason=exc.failure.reason if exc.failure else "INVALID_RESPONSE"
                )
            except Hold as exc:
                row.update(status="HELD", reason=exc.reason)
            except OSError, TimeoutError:
                record_detail("TRANSPORT")
                row.update(status="INVALID_RESPONSE", reason="INVALID_RESPONSE")
            except ValueError, RecursionError:
                row.update(status="INVALID_RESPONSE", reason="INVALID_RESPONSE")
            else:
                self.check_policy(p)
                for i, hit in enumerate(items):
                    if i % 20 == 0:
                        self.check_policy(p)
                    self._save(row, slot, hit)
                row.update(status="DONE" if items else "EMPTY", data_through=through)
                cursor.update(data_through=through, success_at=at)
            elapsed_ms = safe_elapsed_ms(started)
            if elapsed_ms is not None:
                row["elapsed_ms"] = elapsed_ms
            if row["status"] not in ("DONE", "EMPTY"):
                row["detail"] = diag.resolve_failure_detail()
            self.check_policy(p)
            self.store.commit(row, cursor, active_grant=self.grant)
            emit_fetch_log(
                purpose=getattr(self.store.settings, "purpose", None),
                target_day=self.day.isoformat(),
                source_id=p.route,
                status=row["status"],
                reason=row.get("reason", ""),
                detail=row.get("detail"),
                attempt_no=1,
                elapsed_ms=elapsed_ms,
            )
            return self.read(p, slot)

    def _save(self, run, slot, hit):
        # Store only normalized metadata. Do not count ranks/languages as new releases.
        pk, sk = run["pk"], hit_key(hit)
        prior = self.store.get(pk, sk)
        if prior and (prior["policy"] != run["policy"] or prior["grant"] != self.grant):
            raise Hold("PERMISSION_CHANGED")
        row = prior or dict(
            pk=pk,
            sk=sk,
            policy=run["policy"],
            grant=self.grant,
            policy_id=run["policy_id"],
            until=run["until"],
            expires_at=run["expires_at"],
            version=hit.version,
            discovered_at=run["observed_at"],
            requests={},
        )
        if slot in row["requests"]:
            return
        row["requests"][slot] = asdict(hit)
        extra = []
        if not prior:
            seen_pk = f"SEEN#{hit.route}#{identity(hit)}"
            versions = list(self.store.query(seen_pk, "VERSION#"))
            known = any(v["sk"] == "VERSION#" + hit.version for v in versions)
            row["change"] = "KNOWN" if known else "CORRECTED" if versions else "NEW"
            if not known:
                extra.append(
                    dict(
                        pk=seen_pk,
                        sk="VERSION#" + hit.version,
                        first=pk,
                        expires_at=row["expires_at"],
                    )
                )
        self.store.commit(row, *extra, active_grant=self.grant)

    def read(self, p, slot):
        self.check_policy(p)
        pk = self.partition(p.route)
        run = self.store.get(pk, "RUN#" + slot)
        if not run or run["policy"] != p.fingerprint or run["grant"] != self.grant:
            raise Hold("PERMISSION_CHANGED")
        hits = []
        initial = []
        new = corrected = 0
        if run["status"] == "DONE":
            completed = [
                s
                for s in REQUESTS[p.route]
                if self.store.get(pk, "RUN#" + s).get("status") == "DONE"
            ]
            for row in self.store.query(pk, "HIT#"):
                if slot not in row["requests"]:
                    continue
                if row["policy"] != p.fingerprint or row["grant"] != self.grant:
                    raise Hold("PERMISSION_CHANGED")
                data = row["requests"][slot]
                if data["position"] is not None:
                    data["position"] = tuple(data["position"])
                hit = Hit(**data)
                if hit.route != p.route or hit_key(hit) != row["sk"]:
                    raise Hold("INVALID_RESPONSE")
                hits.append(hit)
                if row["change"] == "NEW":
                    initial.append(row["sk"])
                if slot == next(s for s in completed if s in row["requests"]):
                    new += row["change"] == "NEW"
                    corrected += row["change"] == "CORRECTED"
        self.check_policy(p)
        return Result(
            p.route,
            slot,
            run["status"],
            run["observed_at"],
            tuple(hits),
            run.get("reason", "OUTCOME_UNKNOWN" if run["status"] == "RUNNING" else ""),
            run.get("data_through", ""),
            new,
            corrected,
            tuple(initial),
        )
