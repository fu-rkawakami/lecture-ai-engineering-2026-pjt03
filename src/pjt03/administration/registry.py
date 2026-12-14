"""A04 local settings. No articles, response bodies, secrets or learner data on disk."""

import fcntl
import json
import os
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from tempfile import NamedTemporaryFile

from pjt03.adapters.feed_http import HttpsFeed, Reply, Transport
from pjt03.administration.metrics import measure
from pjt03.administration.policy import (
    DEFAULTS,
    Invalid,
    PublicConnection,
    as_source,
    identifier,
    normalize,
)
from pjt03.collection.feed import InvalidFeed, parse_feed
from pjt03.common.clock import JST, Clock, millis, observation_schedule
from pjt03.common.config import ConfigError, Source, encoded, load_sources
from pjt03.run_control.policy import WAIT_REVIEW_MS, Failure, http_failure, retry_after_ms


def inspect_reply(reply: Reply, source: Source, clock: Clock):
    # Observe/evaluation windows remain blinded. No raw XML or links go to the UI.
    batch = parse_feed(reply.payload, source, "dev", clock.now())
    if batch.counts["received"] and not batch.url_hashes:
        raise InvalidFeed()
    articles = sorted(batch.items, key=lambda x: x["published_at"], reverse=True)
    return dict(
        received=batch.counts["received"],
        hidden=batch.counts["outside"],
        held=batch.counts["held"],
        articles=[dict(title=a["title"][:150], at=a["published_at"]) for a in articles[:3]],
    )


def pending(fields):
    return dict(
        fields,
        terms="",
        reviewed_on="",
        expires_on="",
        allow_fetch=False,
        allow_metadata=False,
        allow_model_input=False,
        allow_description_hash=False,
        allow_body_hash=False,
    )


def status(row, now):
    if row.get("retired"):
        return "RETIRED"
    if row.get("blocked"):
        return "BLOCKED"
    src = as_source(row["id"], row["fields"])
    if src.expires_at and millis(now) >= src.expires_at:
        return "EXPIRED"
    if not src.permitted(millis(now), now.astimezone(JST).date()):
        return "REVIEW"
    if row.get("tested") != src.fingerprint:
        return "UNTESTED"
    return "ACTIVE" if row.get("enabled") is True else "PAUSED"


def lookup(db, sid):
    for row in db["entries"]:
        if row["id"] == sid:
            return row
    raise Invalid("MISSING")


def seeded(path):
    # Defaults from the checked-in configuration may be imported only as drafts.
    entries = []
    if path.exists():
        for src in load_sources(path.read_bytes()):
            fields = pending({k: v for k, v in asdict(src).items() if k in DEFAULTS})
            fields.update(name=src.source_id, min_interval_s=src.min_interval_s or 3600)
            fields = json.loads(encoded(fields))
            entries.append(dict(id=src.source_id, fields=normalize(fields), enabled=False))
    return dict(revision=0, entries=entries)


class Registry:
    def __init__(self, path: Path, clock: Clock | None = None, transport: Transport | None = None):
        self.path = path
        self.clock = clock or Clock()
        self.transport = transport

    def read(self):
        if self.path.is_symlink():
            raise Invalid("CONFIG")
        try:
            db = (
                json.loads(self.path.read_bytes())
                if self.path.exists()
                else seeded(self.path.with_name("sources.json"))
            )
            ids = set()
            urls = set()
            if type(db["revision"]) is not int or not isinstance(db["entries"], list):
                raise Invalid("CONFIG")
            for row in db["entries"]:
                src = as_source(row["id"], row["fields"])
                if src.source_id in ids or src.feed_url in urls:
                    raise Invalid("DUPLICATE")
                ids.add(src.source_id)
                urls.add(src.feed_url)
            return db
        except KeyError, TypeError, json.JSONDecodeError, ConfigError:
            raise Invalid("CONFIG") from None

    @contextmanager
    def _write(self, expected=None):
        # Lock the directory so replacing a file cannot change the lock target.
        fd = os.open(self.path.parent, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            db = self.read()
            if expected is not None and db["revision"] != expected:
                raise Invalid("CONFLICT")
            yield db
            db["revision"] += 1
            with NamedTemporaryFile(
                dir=self.path.parent, suffix=".local.json", delete=False
            ) as tmp:
                staged = Path(tmp.name)
                try:
                    tmp.write(encoded(db) + b"\n")
                    tmp.flush()
                    os.fsync(tmp.fileno())
                    os.replace(staged, self.path)
                finally:
                    staged.unlink(missing_ok=True)
        finally:
            os.close(fd)

    def view(self):
        db = self.read()
        now = self.clock.now()
        rows = [
            dict(
                id=r["id"],
                fields=r["fields"],
                status=status(r, now),
                checked=r.get("checked"),
                last=r.get("last"),
                reason=r.get("reason"),
                wait=r.get("wait", 0),
                passed=status(r, now) in {"ACTIVE", "PAUSED"},
            )
            for r in db["entries"]
        ]
        metrics = db.get("metrics", {})
        keys = {"candidates", "judged", "related", "adopted", "held"}
        if not isinstance(metrics, dict):
            raise Invalid("CONFIG")
        for sid, counts in metrics.items():
            lookup(db, sid)
            if (
                not isinstance(counts, dict)
                or counts.keys() != keys
                or any(type(n) is not int or n < 0 for n in counts.values())
                or not 0 <= counts["related"] <= counts["judged"] <= counts["candidates"]
                or max(counts["adopted"], counts["held"]) > counts["candidates"]
            ):
                raise Invalid("CONFIG")
        return dict(
            revision=db["revision"],
            entries=rows,
            now=millis(now),
            metrics=metrics,
            metrics_at=db.get("metrics_at"),
        )

    def record_metrics(self, reports, book, now):
        """Operator snapshot of a finalized cohort. Never accept counts via browser input."""
        reports = tuple(reports)
        snapshot = measure(reports, book, now)
        with self._write() as db:
            if db.get("metrics_at", 0) > millis(now):
                raise Invalid("CONFLICT")
            for report in reports:
                for s in report.event.stories:
                    row = lookup(db, s.source.source_id)
                    if s.source.feed_url != row["fields"]["feed_url"]:
                        raise Invalid("MISSING")
            db.update(metrics=snapshot, metrics_at=millis(now))

    def active(self) -> tuple[Source, ...]:
        now = self.clock.now()
        return tuple(
            as_source(row["id"], row["fields"])
            for row in self.read()["entries"]
            if status(row, now) == "ACTIVE"
        )

    def registered(self, when) -> tuple[Source, ...]:
        """Snapshot for F01. Do not start work for a slot before activation or a probe hold."""
        now = self.clock.now()
        sources = []
        for row in self.read()["entries"]:
            if status(row, now) != "ACTIVE":
                continue
            src = as_source(row["id"], row["fields"])
            if millis(observation_schedule(when, src.hours_jst)[0]) < row["enabled_at"]:
                continue
            if millis(now) < max(row.get("probe_wait", 0), row.get("busy_until", 0)):
                continue
            sources.append(src)
        return tuple(sources)

    def current(self, src: Source) -> bool:
        return src in self.active()

    def command(self, req: dict):
        if (
            type(req) is not dict
            or set(req) != {"revision", "op", "id", "fields"}
            or type(req["revision"]) is not int
            or type(req["id"]) is not str
            or type(req["op"]) is not str
            or type(req["fields"]) is not dict
        ):
            raise Invalid("CONFIG")
        op, sid, rev = req["op"], req["id"], req["revision"]
        if op == "test":
            if req["fields"]:
                raise Invalid("CONFIG")
            return self._request(sid, {}, rev=rev)
        with self._write(rev) as db:
            now = self.clock.now()
            row = lookup(db, sid) if sid else None
            if row and row.get("retired"):
                raise Invalid("RETIRED")
            if op == "save":
                fields = normalize(req["fields"])
                url = fields["feed_url"]
                if row and url != row["fields"]["feed_url"]:
                    row.update(enabled=False, retired=True, retired_at=millis(now))
                    row = None
                    fields = pending(fields)
                if row is None:
                    sid = identifier(url)
                    if any(r["fields"]["feed_url"] == url or r["id"] == sid for r in db["entries"]):
                        raise Invalid("DUPLICATE")
                    row = dict(id=sid, enabled=False)
                    db["entries"].append(row)
                src = as_source(sid, fields)
                original = row.get("fields")
                if not original or src != as_source(sid, original):
                    row.update(enabled=False, tested=None, reason=None, checked=None)
                if row.get("blocked"):
                    reviewed = fields.get("reviewed_on") or ""
                    if (
                        not src.policy_id
                        or reviewed <= original["reviewed_on"]
                        or reviewed < row.get("blocked_on", now.astimezone(JST).date().isoformat())
                        or reviewed > now.astimezone(JST).date().isoformat()
                    ):
                        raise Invalid("REVIEW")
                    row.update(blocked=False, enabled=False, tested=None, reason=None, checked=None)
                row["fields"] = fields
            elif not row:
                raise Invalid("MISSING")
            elif op == "pause":
                row["enabled"] = False
            elif op == "enable":
                if status(row, now) not in ("ACTIVE", "PAUSED"):
                    raise Invalid("TEST_REQUIRED")
                if not row.get("enabled"):
                    row["enabled_at"] = millis(now)
                row["enabled"] = True
            else:
                raise Invalid("CONFIG")
            row.update(updated_at=millis(now))
        return dict(id=sid)

    def fetch(self, src: Source, headers: dict):
        # This check runs again at the network boundary, even for cached schedules.
        try:
            return self._request(src.source_id, headers, scheduled=src)
        except Invalid as error:
            if str(error) in ("WAIT", "BUSY"):
                return Failure("TEMPORARY_FAILURE", temporary=True, cause="internal")
            return Failure("SOURCE_DISABLED", cause="internal")

    def _request(self, sid, headers, *, rev=None, scheduled=None):
        probe = scheduled is None
        with self._write(rev) as db:
            row = lookup(db, sid)
            src = as_source(sid, row["fields"])
            now = self.clock.now()
            state = status(row, now)
            if state in ("RETIRED", "BLOCKED", "REVIEW", "EXPIRED"):
                raise Invalid(state)
            if not probe and (state != "ACTIVE" or scheduled != src):
                raise Invalid("REVIEW")
            if row.get("busy_until", 0) > millis(now):
                raise Invalid("BUSY")
            if row.get("wait", 0) > millis(now):
                raise Invalid("WAIT")
            stamp = millis(now)
            if probe:
                row["probe_wait"] = stamp + src.min_interval_s * 1000
            row.update(
                wait=stamp + src.min_interval_s * 1000, busy_until=stamp + 60_000, request_at=stamp
            )
        # No file lock while waiting on a public endpoint. A stale result cannot grant access.
        client = self.transport or HttpsFeed(
            {src.policy_id: src.fingerprint}, connection_factory=PublicConnection
        )
        try:
            reply = client.get(src, headers)
        except ConfigError:
            reply = Failure("NON_PUBLIC", block=True)
        except OSError, UnicodeError, ValueError:
            reply = Failure("FETCH_CONFIG_ERROR", block=True)
        preview = None
        after = millis(self.clock.now())
        wait = 0
        if isinstance(reply, Failure):
            failure = reply
        else:
            failure = http_failure(reply.status)
            try:
                wait = retry_after_ms(reply.header("Retry-After"), after)
            except ValueError:
                if reply.status != 200 and not (failure and failure.block):
                    failure = Failure("FETCH_CONFIG_ERROR", block=True)
            if wait - after > WAIT_REVIEW_MS and not (failure and failure.block):
                failure = Failure("RETRY_AFTER_REVIEW", block=True)
            if probe and not failure:
                try:
                    if reply.status != 200:
                        raise InvalidFeed()
                    preview = inspect_reply(reply, src, self.clock)
                except InvalidFeed:
                    failure = Failure("INVALID_FEED")
        reason = failure.reason if failure else "OK"
        stale = False
        with self._write() as db:
            row = lookup(db, sid)
            row["wait"] = max(row.get("wait", 0), wait)
            if probe:
                row["probe_wait"] = max(row.get("probe_wait", 0), wait)
            if row.get("request_at") != stamp:
                stale = True
            else:
                row.pop("busy_until", None)
                stale = (
                    src != as_source(sid, row["fields"])
                    or row.get("retired")
                    or (not probe and not row["enabled"])
                    or not src.permitted(after, self.clock.now().astimezone(JST).date())
                )
                if failure and failure.block:
                    row.update(
                        blocked=True,
                        blocked_on=self.clock.now().astimezone(JST).date().isoformat(),
                        enabled=False,
                        tested=None,
                        reason=reason,
                    )
                if not stale:
                    if probe:
                        row.update(
                            checked=after,
                            reason=reason,
                            tested=src.fingerprint if not failure else None,
                        )
                        if failure:
                            row["enabled"] = False
                    elif not failure:
                        row["last"] = after
        if stale:
            if probe:
                raise Invalid("CONFLICT")
            return Failure("SOURCE_DISABLED")
        if not probe:
            return reply
        return dict(id=sid, **({"error": reason} if failure else {"preview": preview}))
