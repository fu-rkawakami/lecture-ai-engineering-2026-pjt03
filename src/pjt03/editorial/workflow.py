"""Two-pass editorial rehearsal. All calls require current grants and a reservation."""

from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import datetime, time
from typing import Protocol

from pjt03.common.clock import JST, Clock
from pjt03.common.config import ConfigError, digest, encoded
from pjt03.editorial.checks import Article, Question, article, check_hints, question
from pjt03.editorial.claims import (
    Proof,
    criteria,
    reference,
    selection_data,
    sentences,
    verify_claims,
)
from pjt03.editorial.events import Event
from pjt03.editorial.permissions import Permissions
from pjt03.editorial.response import parse_response
from pjt03.editorial.selection import (
    LECTURES,
    ROOT,
    TOPIC_HASH,
    TOPICS,
    Hold,
    Selection,
    check_exclusions,
    priority,
    select,
)
from pjt03.editorial.units import check_input, split_source, tag_sentences
from pjt03.run_control.costs import MAX_DRAFT_EVENTS, ROUTES, Budget, Route, Usage


@dataclass(frozen=True)
class Response:
    text: object
    usage: Usage | None


class Responder(Protocol):
    model_id: str
    route: Route

    def reply(self, step: str, instruction: str, data: bytes) -> Response: ...
    def restore(self, step: str, data: bytes) -> Response: ...


@dataclass(frozen=True)
class Call:
    stage: str
    model_id: str
    prompt_path: str
    prompt_hash: str
    config_hash: str
    topic_hash: str
    code_rev: str
    version: str
    input_hash: str
    output_hash: str
    route: Route
    usage: Usage
    elapsed_ms: int
    estimated_micro_usd: int


@dataclass(frozen=True)
class Report:
    event: Event
    status: str
    reason: str
    calls: tuple[Call, ...]
    permissions: Permissions = field(compare=False, repr=False)
    grants: tuple[str, ...]
    selection: Selection | None = None
    article: Article | None = None
    proof: Proof | None = None
    question: Question | None = None
    question_issue: str | None = None

    @property
    def article_version(self) -> str:
        if self.article is None or self.status != "READY" or not self.selection or not self.proof:
            raise Hold("NOT_READY")
        return digest(
            encoded([reference(self.selection, self.article, self.grants), asdict(self.proof)])
        )

    def confirm(self, now: datetime, channel: str) -> None:
        if (
            not self.selection
            or self.event != self.selection.event
            or not self.article
            or not self.proof
            or self.status != "READY"
            or not self.proof.claims
            or self.proof.reference != reference(self.selection, self.article, self.grants)
        ):
            raise Hold("UNCHECKED_TEXT")
        self.permissions.check(self.event, now, self.grants, channel=channel)

    @property
    def question_version(self) -> str | None:
        if self.question is None:
            return None
        return digest(encoded([self.article_version, asdict(self.question)]))


@dataclass(frozen=True)
class Session:
    clock: Clock
    budget: Budget
    permissions: Permissions
    resolve: Callable[[Event, str, Route], Responder]
    delivery_at: datetime
    code_rev: str
    banned: tuple[str, ...] = ()

    @property
    def day(self):
        return self.delivery_at.astimezone(JST).date()

    def permitted_now(self, event: Event, grants: tuple[str, ...] | None):
        now = self.clock.now()
        if now >= datetime.combine(self.day, time(6, 45), JST):
            raise Hold("EDIT_CLOSED")
        return self.permissions.check(event, now, grants)


@dataclass
class _Work:
    event: Event
    session: Session
    calls: list[Call] = field(default_factory=list)
    grants: tuple[str, ...] = ()
    selection: Selection | None = None

    def report(self, status, reason, **kwargs):
        return Report(
            self.event,
            status,
            reason,
            tuple(self.calls),
            self.session.permissions,
            self.grants,
            self.selection,
            **kwargs,
        )

    def call(self, stage: str, **payload):
        ctx = self.session
        lead = self.event.lead
        path = f"prompts/{stage}.txt"
        prompt = (ROOT / path).read_bytes()
        source_data = {"version": lead.version, "title": lead.title, "facts": lead.facts}
        if stage == "check":
            tagged = check_input(split_source(lead.facts), tag_sentences(payload["sentences"]))
            source_data["facts"], payload["sentences"] = tagged.values()
        data = encoded({"source_data": source_data, **payload})
        route = ROUTES[stage]
        ctx.permitted_now(self.event, self.grants)
        model = ctx.resolve(self.event, stage, route)
        if model.model_id != "fixed-response-v1" or model.route != route:
            raise Hold("ROUTE_DENIED")
        config_hash = digest(
            encoded(
                [
                    self.grants,
                    ctx.banned,
                    asdict(route),
                    ctx.budget.max_inputs,
                    ctx.budget.max_outputs,
                ]
            )
        )
        request_hash = digest(
            encoded([config_hash, TOPIC_HASH, ctx.code_rev, digest(prompt), digest(data)])
        )
        clock = ctx.clock
        now = clock.now()
        try:
            ticket = ctx.budget.reserve(ctx.day, now, self.event.event_id, stage, request_hash)
        except Hold as exc:
            if exc.reason != "ALREADY_SETTLED":
                raise
            # Only an immutable, local reply may be reconstructed. Never send a second request.
            ctx.permitted_now(self.event, self.grants)
            row = ctx.budget.completed(ctx.day, self.event.event_id, stage, request_hash)
            result = model.restore(stage, data)
            if (
                not result.usage
                or asdict(result.usage) != row["usage"]
                or digest(encoded(result.text)) != row["output_hash"]
            ):
                raise Hold("REVISION_MISMATCH") from None
            cost = row["actual_micro_usd"]
            elapsed = row["finished_at"] - row["reserved_at"]
        else:
            try:
                ctx.permitted_now(self.event, self.grants)
                if clock.now().astimezone(JST).date() != now.astimezone(JST).date():
                    raise Hold("RESERVATION_DAY_CHANGED")
            except ConfigError, Hold:
                ctx.budget.settle(ticket, clock.now(), "CANCELLED")
                raise
            start = clock.monotonic()
            try:
                result = model.reply(stage, prompt.decode(), data)
                if not isinstance(result, Response):
                    raise TypeError("Unrecognized response")
                elapsed = int((clock.monotonic() - start) * 1000)
            except Exception:
                ctx.budget.settle(ticket, clock.now(), "UNKNOWN")
                raise Hold("OUTCOME_UNKNOWN") from None
            try:
                out_hash = digest(encoded(result.text))
            except TypeError, ValueError, OverflowError, RecursionError:
                out_hash = ""
            try:
                cost = ctx.budget.settle(
                    ticket, clock.now(), "DONE", usage=result.usage, output_hash=out_hash
                )
            except Hold as exc:
                if exc.reason == "USAGE_UNKNOWN":
                    ctx.budget.settle(ticket, clock.now(), "UNKNOWN")
                raise
            if not out_hash:
                raise Hold()
        self.calls.append(
            Call(
                stage,
                model.model_id,
                path,
                digest(prompt),
                config_hash,
                TOPIC_HASH,
                ctx.code_rev,
                lead.version,
                digest(data),
                digest(encoded(result.text)),
                route,
                result.usage,
                elapsed,
                cost,
            )
        )
        ctx.permitted_now(self.event, self.grants)
        return parse_response(result.text, stage)

    def choose(self):
        self.grants = self.session.permitted_now(self.event, None)
        for s in self.event.stories:
            check_exclusions("\n".join((s.title, *s.facts)), self.session.banned)
        payload = self.call("select", lectures=LECTURES, topics=TOPICS)
        self.selection = select(self.event, payload)
        check_exclusions(self.selection.reason, self.session.banned)
        if not self.selection.included:
            return self.report("EXCLUDED", "NOT_RELEVANT")
        priority(self.selection, self.session.delivery_at)
        return None

    def write(self) -> Report:
        sel = self.selection
        banned = self.session.banned
        draft = article(self.call("article", selection=selection_data(sel)), sel, banned)
        reply = self.call(
            "check",
            reference=reference(sel, draft, self.grants),
            sentences=sentences(draft),
            criteria=criteria(sel, draft),
        )
        proof = verify_claims(draft, sel, self.grants, reply)
        quiz = issue = None
        if sel.topic is None:
            issue = "NO_TOPIC"
        else:
            try:
                quiz = question(
                    self.call(
                        "question",
                        topic=sel.topic,
                        criteria=criteria(sel),
                        draft={k: v for k, v in asdict(draft).items() if k != "related_note"},
                    ),
                    sel,
                    banned,
                )
                check_hints(draft, quiz, sel)
            except Hold as exc:
                quiz, issue = None, exc.reason
        self.session.permissions.check(self.event, self.session.clock.now(), self.grants)
        return self.report(
            "READY", "OK", article=draft, proof=proof, question=quiz, question_issue=issue
        )

    def guarded(self, op):
        try:
            return op()
        except ConfigError as exc:
            reason = (
                "MATERIAL_UNAVAILABLE" if str(exc) == "MATERIAL_UNAVAILABLE" else "PURPOSE_DENIED"
            )
        except Hold as exc:
            reason = exc.reason
        return self.report("DEFERRED" if reason == "DRAFT_LIMIT" else "HELD", reason)


def prepare_many(events: Iterable[Event], session: Session) -> tuple[Report, ...]:
    jobs = [_Work(ev, session) for ev in events]
    if len({job.event.event_id for job in jobs}) != len(jobs):
        raise Hold("DUPLICATE_EVENT")
    results = [job.guarded(job.choose) for job in jobs]
    ranked = sorted(
        (i for i, r in enumerate(results) if r is None),
        key=lambda i: priority(jobs[i].selection, session.delivery_at),
    )
    ready = 0
    for rank, i in enumerate(ranked):
        job = jobs[i]
        if rank >= MAX_DRAFT_EVENTS or ready >= 3:
            results[i] = job.report("DEFERRED", "DRAFT_LIMIT")
            continue
        results[i] = job.guarded(job.write)
        ready += results[i].status == "READY"
    return tuple(results)


def prepare(event: Event, session: Session) -> Report:
    return prepare_many([event], session)[0]
