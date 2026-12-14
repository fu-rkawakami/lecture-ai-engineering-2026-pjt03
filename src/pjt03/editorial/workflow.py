"""Pure editorial checks, with explicit responses and no cloud model credentials."""

from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Protocol

from pjt03.common.config import ConfigError, digest, encoded
from pjt03.editorial.checks import Article, Question, article, check_hints, evidence, question
from pjt03.editorial.events import Event
from pjt03.editorial.response import parse_response
from pjt03.editorial.selection import (
    ROOT,
    TOPIC_HASH,
    TOPICS,
    Hold,
    Selection,
    check_exclusions,
    priority,
    select,
)


class Responder(Protocol):
    model_id: str

    def reply(self, step: str, instruction: str, data: bytes) -> object: ...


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


@dataclass(frozen=True)
class Report:
    event: Event
    status: str
    reason: str
    calls: tuple[Call, ...]
    selection: Selection | None = None
    article: Article | None = None
    evidence: tuple[tuple[int, ...], ...] = ()
    question: Question | None = None
    question_issue: str | None = None

    @property
    def article_version(self) -> str:
        if self.article is None or self.status != "READY":
            raise Hold("NOT_READY")
        return digest(
            encoded(
                [
                    self.event.event_id,
                    [(s.version, s.description_hash) for s in self.event.stories],
                    TOPIC_HASH,
                    selection_data(self.selection),
                    asdict(self.article),
                    self.evidence,
                ]
            )
        )

    @property
    def question_version(self) -> str | None:
        if self.question is None:
            return None
        return digest(encoded([self.article_version, asdict(self.question)]))


def selection_data(value: Selection) -> dict:
    return {k: v for k, v in vars(value).items() if k != "event"}


def prepare(
    event: Event,
    model: Responder,
    *,
    now: datetime,
    delivery_at: datetime,
    code_rev: str,
    banned: tuple[str, ...] = (),
) -> Report:
    lead = event.lead
    calls = []
    selection = None
    source_data = {"version": lead.version, "title": lead.title, "facts": lead.facts}
    config_hash = digest(encoded([banned, [s.source.fingerprint for s in event.stories]]))

    def call(stage, **payload):
        path = f"prompts/{stage}.txt"
        prompt = (ROOT / path).read_bytes()
        data = encoded({"source_data": source_data, **payload})
        answer = model.reply(stage, prompt.decode(), data)
        try:
            content = encoded(answer)
        except TypeError, ValueError, OverflowError:
            raise Hold() from None
        calls.append(
            Call(
                stage,
                model.model_id,
                path,
                digest(prompt),
                config_hash,
                TOPIC_HASH,
                code_rev,
                lead.version,
                digest(data),
                digest(content),
            )
        )
        return parse_response(answer, stage)

    try:
        for s in event.stories:
            s.verify(now)
            check_exclusions("\n".join((s.title, *s.facts)), banned)
        selection = select(event, call("select", lectures=list(range(1, 14)), topics=TOPICS))
        check_exclusions(selection.reason, banned)
        if not selection.included:
            return Report(event, "EXCLUDED", "NOT_RELEVANT", tuple(calls), selection)
        priority(selection, delivery_at)
        chosen = selection_data(selection)
        draft = article(call("article", selection=chosen), selection, banned)
        proof = evidence(draft, selection, call("check", draft=asdict(draft)))
        quiz = None
        issue = None
        if selection.topic is None:
            issue = "NO_TOPIC"
        else:
            try:
                quiz = question(
                    call("question", topic=selection.topic, draft=asdict(draft)), selection, banned
                )
                check_hints(draft, quiz, selection)
            except Hold as exc:
                quiz = None
                issue = exc.reason
        return Report(event, "READY", "OK", tuple(calls), selection, draft, proof, quiz, issue)
    except ConfigError as exc:
        reason = "MATERIAL_UNAVAILABLE" if str(exc) == "MATERIAL_UNAVAILABLE" else "PURPOSE_DENIED"
    except Hold as exc:
        reason = exc.reason
    return Report(event, "HELD", reason, tuple(calls), selection)
