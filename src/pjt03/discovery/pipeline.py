"""Join daily discovery to approved primary evidence. No automatic publication."""

from collections import defaultdict
from dataclasses import dataclass, replace

from pjt03.adapters.dynamo import Conflict
from pjt03.common.clock import earliest, millis
from pjt03.common.config import Hold, OperationsLedger, digest, encoded
from pjt03.common.rehearsal import bind_source_end
from pjt03.daily.calls import check_input
from pjt03.daily.desk import minute
from pjt03.daily.early import intake_age
from pjt03.daily.inbox import collect
from pjt03.daily.policy import Permit
from pjt03.daily.scope import source_event
from pjt03.editorial.events import Event

from .primary import Primary, Refused, evidence_hash, evidence_version, protected_domain, resolve
from .publishers import RESEARCH_POSTS
from .runs import REQUESTS, Policy, Result, Runs, hit_key
from .types import Hit, Invalid


def reference(hit):
    return hit.route, hit_key(hit)


@dataclass(frozen=True)
class Approval:
    """One reviewed source, authorized individually or under a versioned feed rule."""

    primary: Primary
    refs: tuple[tuple[str, str], ...]
    related_ids: tuple[str, ...] = ()
    rule_id: str | None = None

    @property
    def event_id(self):
        return digest(encoded(("source", self.primary.announcement.official)))

    @property
    def fingerprint(self):
        a = self.primary.announcement
        return digest(
            encoded(
                [
                    "approval-v1",
                    self.primary.source.fingerprint,
                    self.primary.kind,
                    a.issuer,
                    a.product,
                    a.release,
                    a.change,
                    a.day.isoformat(),
                    a.official,
                    sorted(self.refs),
                    sorted(self.related_ids),
                    *([self.rule_id] if self.rule_id is not None else []),
                ]
            )
        )


@dataclass(frozen=True)
class Batch:
    results: tuple[Result, ...]
    events: tuple[Event, ...]
    held: dict[tuple[str, str], str]
    references: dict[str, tuple[tuple[str, str], ...]]
    paper_holds: int


@dataclass
class Journal:
    runs: Runs
    permit: Permit
    policies: tuple[Policy, ...] = ()

    def _check(self):
        if (
            self.permit.purpose != self.runs.store.settings.purpose
            or self.permit.grant != self.runs.grant
        ):
            raise Hold("PURPOSE_DENIED")
        self.permit.check(self.runs.clock.now(), self.runs.grant)
        return self.runs.check()

    def _eligible(self, event):
        age = millis(minute(self.runs.day, 7)) - event.lead.published_at
        return 0 <= age <= intake_age(self.runs.day) and event.event_id not in self.permit.excluded

    def _allow(self, approval):
        setup = self._check()
        permissions = setup.get("primary_approvals", [])
        if not isinstance(permissions, list) or approval.fingerprint not in permissions:
            raise Hold("PERMISSION_DENIED")
        rule = approval.rule_id
        if rule is not None:
            from pjt03.operations.feed_rules import active

            if not active(setup, rule, self.runs.clock.now()):
                raise Hold("PERMISSION_CHANGED")
        if (
            not approval.refs
            or protected_domain(approval.primary.announcement.official)
            or protected_domain(approval.primary.source.feed_url)
        ):
            raise Hold("PURPOSE_DENIED")
        if self.permit.excluded.intersection((approval.event_id, *approval.related_ids)):
            raise Hold("PURPOSE_DENIED")
        post = RESEARCH_POSTS.get(approval.primary.announcement.official)
        if approval.primary.kind == "hub_card":
            from .hub_card import validate_scope

            scope = setup.get("feed_rules", {}).get(rule, {})
            if not scope.get("hub_card") or scope["feed"] != approval.primary.source.feed_url:
                raise Hold("PERMISSION_CHANGED")
            post = validate_scope(scope)
        if post and (not post.accepts(approval.primary) or len(approval.refs) != 1):
            raise Hold("PERMISSION_CHANGED")
        if any(route in ("official_rss", "report_rss") for route, _ in approval.refs):
            from pjt03.operations.direct_feed import verify

            verify(self.runs, approval, setup)
            return
        for route, key in approval.refs:
            policy = next((p for p in self.policies if p.route == route), None)
            if not policy:
                raise Hold("PERMISSION_CHANGED")
            self.runs.check_policy(policy)
            pk = self.runs.partition(route)
            row = self.runs.store.get(pk, key)
            if (
                not key.startswith("HIT#")
                or row.get("policy") != policy.fingerprint
                or row.get("grant") != self.runs.grant
                or not any(
                    self.runs.store.get(pk, "RUN#" + slot).get("status") == "DONE"
                    for slot in row["requests"]
                )
                or any(protected_domain(d["url"]) for d in row["requests"].values())
                or (
                    post
                    and (
                        route != "hf_hub"
                        or row.get("expires_at", 0) * 1000 <= millis(self.runs.clock.now())
                        or not all(
                            post.identifies(d) and d["route"] == route
                            for d in row["requests"].values()
                        )
                    )
                )
            ):
                raise Hold("PERMISSION_CHANGED")

    def _cursor(self, endpoint):
        pk, sk = "PRIMARY_CURSOR", digest(endpoint.encode())
        return self.runs.store.get(pk, sk) or dict(pk=pk, sk=sk)

    def _reserve(self, approval):
        self._allow(approval)
        source = approval.primary.source
        return self.reserve_endpoint(source.feed_url, source.min_interval_s)

    def reserve_endpoint(self, endpoint, interval, *, setup_revision=None):
        cursor = self._cursor(endpoint)
        at = millis(self.runs.clock.now())
        if cursor.get("blocked"):
            raise Hold("ROUTE_BLOCKED")
        if not interval or at < max(
            cursor.get("next_at", 0), cursor.get("at", 0) + interval * 1000
        ):
            return False
        cursor.update(at=at, next_at=at + interval * 1000)
        self.runs.store.commit(cursor, active_grant=self.runs.grant, setup_revision=setup_revision)
        return True

    def fetch_endpoint(self, url, allowed, *, kind):
        try:
            return self.runs.get(url, allowed, kind=kind)
        except Refused as exc:
            cursor = self._cursor(url)
            exc.apply(cursor, millis(self.runs.clock.now()))
            self.runs.store.commit(cursor, active_grant=self.runs.grant)
            raise

    def resolve_evidence(self, approval, *, expected_version=None, cache=None):
        return self._resolve(approval, cache if cache is not None else {}, expected_version)

    def cache_key(self, approval):
        source = approval.primary.source
        return (
            self.permit.purpose,
            self.runs.grant,
            self.runs.day,
            source.feed_url,
            source.fingerprint,
            approval.primary.kind,
        )

    def _resolve(self, approval, cache, expected_version=None):
        # Retain a bounded document only for this pass and this source permission.
        source = approval.primary.source
        key = self.cache_key(approval)

        def authorize(_):
            self._allow(approval)
            if key not in cache and any(
                route in ("official_rss", "report_rss") for route, _ in approval.refs
            ):
                # A cold restart must never repeat the one pre-authorized feed GET.
                raise Hold("EVIDENCE_REQUIRED")
            if key not in cache and not self._reserve(approval):
                raise Hold("INTERVAL")
            return True

        def fetch(url, allowed, *, kind):
            if url != source.feed_url or allowed != (url,) or kind != approval.primary.kind:
                raise Invalid()
            if key not in cache:
                cache[key] = self.fetch_endpoint(url, allowed, kind=kind)
            return cache[key]

        story = resolve(
            approval.primary,
            self.runs.clock.now(),
            purpose=self.permit.purpose,
            authorize=authorize,
            expected_version=expected_version,
            get=fetch,
        )
        self._allow(approval)
        if (
            approval.rule_id
            and source.source_id == "report"
            and story.title != story.announcement.change
        ):
            raise Hold("EVIDENCE_CHANGED")
        at = millis(self.runs.clock.now())
        if at >= story.source.expires_at:
            raise Hold("PERMISSION_CHANGED")
        event = Event(
            approval.event_id, (story,), routes=tuple(sorted({r for r, _ in approval.refs}))
        )
        if not self._eligible(event):
            raise Hold("OUTSIDE_WINDOW")
        # Pin evidence without storing any source text. A different version needs a new review.
        pk, sk = f"EVIDENCE#{self.runs.day}", event.event_id
        pin = self.runs.store.get(pk, sk)
        if pin:
            if (
                pin["approval"] != approval.fingerprint
                or pin["version"] != story.version
                or pin["grant"] != self.runs.grant
            ):
                raise Hold("EVIDENCE_CHANGED")
            bind_source_end(event.event_id, pin.get("retention_until"))
        elif expected_version is not None:
            raise Hold("EVIDENCE_REQUIRED")
        else:
            expires = earliest(
                self.permit.until,
                story.source.expires_at,
                *(p.until for p in self.policies if p.route in event.routes),
            )
            saved_pin = dict(
                pk=pk,
                sk=sk,
                approval=approval.fingerprint,
                refs=sorted(approval.refs),
                grant=self.runs.grant,
                version=story.version,
                checksum=story.description_hash,
                expires_at=expires // 1000,
            )
            self.runs.store.commit(saved_pin, active_grant=self.runs.grant)
            bind_source_end(event.event_id, saved_pin.get("retention_until"))
        return event

    def editorial_inputs(self, event, stage, *, approval=None, **fields):
        """Build the existing editorial request without credentials or transmission."""
        from pjt03.editorial.paper_pilot import LIMITS, inputs

        self._check()
        if stage not in LIMITS or not self._eligible(event):
            raise Hold("PURPOSE_DENIED")
        now = self.runs.clock.now()
        if approval is None:
            check_input(event, self.permit, now)
            if "arxiv" not in event.routes:
                raise Hold("PURPOSE_DENIED")
        else:
            self._allow(approval)
            story = event.lead
            source = approval.primary.source
            pin = self.runs.store.get(f"EVIDENCE#{self.runs.day}", event.event_id)
            checksum = evidence_hash(story.facts)
            if (
                not pin
                or pin["grant"] != self.runs.grant
                or pin["approval"] != approval.fingerprint
                or pin["expires_at"] * 1000 <= millis(now)
                or event.event_id != approval.event_id
                or len(event.stories) != 1
                or event.routes != tuple(sorted({r for r, _ in approval.refs}))
                or story.source != source
                or story.announcement != approval.primary.announcement
                or not source.allow_model_input
                or story.url != story.announcement.official
                or not story.facts
                or story.description_hash != checksum
                or pin["checksum"] != checksum
                or pin["version"] != story.version
                or story.version
                != evidence_version(approval.primary, story.title, story.published_at, checksum)
            ):
                raise Hold("EVIDENCE_CHANGED")
        return inputs(
            event,
            stage,
            daily=True,
            edition=self.runs.day,
            early=self.runs.store.settings == OperationsLedger("early"),
            **fields,
        )

    def prepare(self, approvals=(), *, load_papers=collect) -> Batch:
        self._check()
        results = []
        for p in self.policies:
            if p.route not in REQUESTS:
                raise Hold("PERMISSION_DENIED")
            for slot in REQUESTS[p.route]:
                self._check()
                try:
                    results.append(self.runs.discover(p, slot))
                except Hold as exc:
                    results.append(
                        Result(
                            p.route, slot, "HELD", millis(self.runs.clock.now()), reason=exc.reason
                        )
                    )
        self._check()
        try:
            papers = load_papers(
                self.runs.store,
                self.runs.clock.now(),
                purpose=self.permit.purpose,
                grant=self.runs.grant,
                revalidate=self._check,
            )
        except Hold as exc:
            if exc.reason in (
                "PERMISSION_CHANGED",
                "PERMISSION_DENIED",
                "PURPOSE_DENIED",
                "WINDOW_CLOSED",
            ):
                raise
            papers = []
            results.append(
                Result("arxiv", "rss", "HELD", millis(self.runs.clock.now()), reason=exc.reason)
            )
        events = {}
        refs = defaultdict(set)
        held = {}
        paper_hits = []
        paper_holds = getattr(papers, "held", 0)
        for event in papers:
            if not self._eligible(event):
                continue
            try:
                check_input(event, self.permit, self.runs.clock.now())
                story = event.lead
                hit = Hit(
                    "arxiv",
                    story.version.rsplit("v", 1)[0],
                    story.title,
                    story.url,
                    "primary",
                    revision=story.version,
                )
            except Hold as exc:
                self._check()
                if exc.reason != "PURPOSE_DENIED":
                    raise
                paper_holds += 1
                continue
            except Invalid:
                paper_holds += 1
                continue
            paper_hits.append(hit)
            events[event.event_id] = replace(event, routes=("arxiv",))
            refs[event.event_id].add(reference(hit))
        if not results or results[-1].route != "arxiv":
            results.append(
                Result(
                    "arxiv",
                    "rss",
                    "DONE" if paper_hits else "EMPTY",
                    millis(self.runs.clock.now()),
                    tuple(paper_hits),
                )
            )
        hits = {reference(h): h for r in results if r.route != "arxiv" for h in r.items}
        for ref, h in hits.items():
            held[ref] = "EVIDENCE_REQUIRED"
            if h.route == "web_search" and protected_domain(h.url):
                try:
                    eid = source_event(h.url)
                except Hold:
                    continue
                if eid in events and h.url in (
                    events[eid].lead.url,
                    "https://arxiv.org/abs/" + events[eid].lead.version.rsplit("v", 1)[0],
                ):
                    refs[eid].add(ref)
                    events[eid] = replace(events[eid], routes=("arxiv", "web_search"))
                    del held[ref]
        # Reject ambiguous assignments in both directions before touching the network.
        assignments = defaultdict(set)
        matches = defaultdict(set)
        registered = self._check().get("primary_approvals", [])
        for a in approvals:
            if (
                isinstance(registered, list)
                and a.fingerprint in registered
                and a.refs
                and set(a.refs) <= hits.keys()
            ):
                matches[a.event_id].add(a)
                for ref in a.refs:
                    assignments[ref].add(a.event_id)
        cache = {}
        for eid, options in matches.items():
            if len(options) != 1:
                continue
            a = next(iter(options))
            if any(len(assignments[r]) != 1 for r in a.refs):
                continue
            try:
                events[eid] = self._resolve(a, cache)
            except Hold as exc:
                for ref in a.refs:
                    held[ref] = exc.reason
                continue
            except (Invalid, Conflict) as exc:
                reason = "STORE_CONFLICT" if isinstance(exc, Conflict) else "INVALID_PRIMARY"
                if isinstance(exc, Refused) and exc.failure:
                    reason = exc.failure.reason
                for ref in a.refs:
                    held[ref] = reason
                continue
            refs[eid].update(a.refs)
            for ref in a.refs:
                held.pop(ref, None)
        self._check()
        for p in self.policies:
            if any(r.route == p.route and r.items for r in results):
                self.runs.check_policy(p)
        return Batch(
            tuple(results),
            tuple(events.values()),
            held,
            {k: tuple(sorted(v)) for k, v in refs.items()},
            paper_holds,
        )
