"""Opt-in single-request model probe on the pinned synthetic fixture."""

import json
from dataclasses import asdict, dataclass
from datetime import date, datetime

from pjt03.adapters import models
from pjt03.collection.feed import normalize
from pjt03.common.clock import JST, Clock, millis, utc
from pjt03.common.config import ConfigError, Source, digest, encoded
from pjt03.editorial.checks import article
from pjt03.editorial.claims import selection_data
from pjt03.editorial.events import Announcement, Event, Story
from pjt03.editorial.response import parse_response
from pjt03.editorial.selection import ROOT, TOPIC_BYTES, Hold, select
from pjt03.run_control import costs, model_policy
from pjt03.run_control.costs import Budget, Route, Usage

PROBE_REVISION = "probe-v1"
INPUT_BYTE_ENVELOPE = 8192
_SYNTH = "tests/fixtures/news/synthetic.json"
_TOPICS = "config/topics.json"
PINNED_SHA256 = {
    _SYNTH: "cb7fc2aae0aae0c2e4cdf0e254930f0b1afeb9b256688b9bcbb9de1a3438ed42",
    _TOPICS: "f0797f4c3ab6c620b71ff8adbcc82aa4164f385ee70ef557c53659d9b88bcd52",
    "prompts/probe-select-v1.txt": "bc63969e2aa9519f77cadc10a89c60b41f6f347cf758937fb1b6f1a0ce1a106e",
    "prompts/probe-article-v1.txt": "52bc1eda3d07433cced8ee95a235cb9f3657cbc98b2d61f5da4f95f3d500e7cd",
}
_SOURCE = Source(
    "probe_fixture",
    "https://kairo.example.invalid/feed.xml",
    enabled=True,
    allow_fetch=True,
    allow_metadata=True,
    allow_model_input=True,
    allow_description_hash=True,
    policy_id="probe-synthetic-v1",
    reviewed_on="2026-12-01",
    min_interval_s=60,
)


@dataclass(frozen=True)
class Report:
    status: str
    stage: str
    route: Route
    reason: str
    usage: Usage | None
    spent_micro_usd: int
    held_micro_usd: int
    simulated: bool
    failed_check: str = ""

    def public(self) -> dict:
        return asdict(self)


def _pinned(rel: str) -> bytes:
    try:
        raw = (ROOT / rel).read_bytes()
    except OSError:
        raise ConfigError("MATERIAL_UNAVAILABLE") from None
    if digest(raw) != PINNED_SHA256.get(rel):
        raise ConfigError("MATERIAL_UNAVAILABLE")
    return raw


def _config(provider, budget, clock, live, api_key, bedrock_client):
    routes = {
        "openai": ("select", costs.ROUTES["select"]),
        "google": ("article", costs.ROUTES["article"]),
        "bedrock": ("article", costs.NOVA_LITE),
    }
    if (
        type(provider) is not str
        or provider not in routes
        or type(live) is not bool
        or not isinstance(budget, Budget)
        or not callable(getattr(clock, "now", None))
    ):
        raise ConfigError()
    stage, route = routes[provider]
    if not isinstance(route, Route):
        raise ConfigError()
    if route.provider != provider:
        raise Hold("ROUTE_DENIED")
    if not live:
        return stage, route, None
    if provider == "bedrock":
        if bedrock_client is None or api_key is not None:
            raise ConfigError()
        return stage, route, None
    key = api_key if type(api_key) is str else ""
    if bedrock_client is not None or not key or any(not 33 <= ord(c) <= 126 for c in key):
        raise ConfigError()
    return stage, route, key


def probe(
    provider: str,
    budget: Budget,
    clock: Clock,
    *,
    live: bool = False,
    api_key: str | None = None,
    bedrock_client=None,
) -> Report:
    stage, route, key = _config(provider, budget, clock, live, api_key, bedrock_client)
    try:
        now = utc(clock.now())
    except TypeError, ValueError:
        raise ConfigError() from None
    files = {rel: _pinned(rel) for rel in PINNED_SHA256}
    # Keep the original connectivity probe identical to its pinned v1 inputs.
    if digest(TOPIC_BYTES) != PINNED_SHA256[_TOPICS]:
        raise ConfigError("MATERIAL_UNAVAILABLE")
    row, topics = json.loads(files[_SYNTH])[0], json.loads(files[_TOPICS])
    prompt = "prompts/probe-article-v1.txt" if stage == "article" else "prompts/probe-select-v1.txt"
    prompt_bytes, facts = files[prompt], tuple(row["facts"])
    info = {**row["announcement"], "day": date.fromisoformat(row["announcement"]["day"])}
    story = Story(
        row["url"],
        row["title"],
        millis(datetime.fromisoformat(row["when"])),
        "probe-synthetic-v1",
        facts,
        Announcement(**info),
        _SOURCE,
        digest(normalize("\n".join(facts)).encode()),
    )
    story.verify(now)
    event = Event(f"probe:{row['id']}", (story,))
    selection = select(event, row["responses"]["select"])
    body = {
        "source_data": {"version": story.version, "title": story.title, "facts": story.facts},
        **(
            {"lectures": list(range(1, 14)), "topics": topics}
            if stage == "select"
            else {"selection": selection_data(selection)}
        ),
    }
    data = encoded(body)
    if len(prompt_bytes) + len(data) > INPUT_BYTE_ENVELOPE:
        raise ConfigError()
    limits = (budget.limit_micro_usd, budget.max_inputs, budget.max_outputs)
    if not all(type(n) is int and n > 0 for n in limits) or budget.max_inputs < INPUT_BYTE_ENVELOPE:
        raise Hold("BUDGET_BLOCKED")
    req_hash = digest(
        encoded(
            [
                PROBE_REVISION,
                stage,
                asdict(route),
                budget.max_inputs,
                budget.max_outputs,
                *PINNED_SHA256.values(),
                digest(prompt_bytes),
                digest(data),
            ]
        )
    )
    day, simulated = now.astimezone(JST).date(), not live
    event_id = f"probe:{'live' if live else 'offline'}:{provider}:{row['id']}"
    ticket = budget.reserve(day, now, event_id, stage, req_hash, route=route, simulated=simulated)
    now_send = utc(clock.now())
    if now_send.astimezone(JST).date() != day:
        budget.settle(ticket, now_send, "CANCELLED", reason="RESERVATION_DAY_CHANGED")
        raise Hold("RESERVATION_DAY_CHANGED")

    def unknown(at: datetime, reason: str) -> Report:
        budget.settle(ticket, at, "UNKNOWN", reason=reason)
        held = route.micros(budget.max_inputs, budget.max_outputs)
        return Report("UNKNOWN", stage, route, reason, None, 0, held, simulated)

    def settle_usage(
        at, outcome, status, reason, usage, *, out_hash="", failed_check="", stop=False
    ):
        try:
            spent = budget.settle(
                ticket,
                at,
                outcome,
                usage=usage,
                failed_check=failed_check,
                output_hash=out_hash,
                stop_route=stop,
                reason=reason,
            )
        except Hold as exc:
            if exc.reason == "USAGE_UNKNOWN":
                return unknown(at, "USAGE_UNKNOWN")
            raise
        if not simulated and spent > route.micros(budget.max_inputs, budget.max_outputs):
            status, reason = "STOPPED", "COST_OVERRUN"
        return Report(status, stage, route, reason, usage, spent or 0, 0, simulated, failed_check)

    def finish(at: datetime, raw_text: object, usage: object) -> Report:
        failed_check = "ENVELOPE" if raw_text is None else "JSON"
        try:
            parsed = parse_response(raw_text, stage)
            # Only emit a fixed category. Never log values or key names supplied by a model.
            failed_check = "FIELDS" if parsed.keys() != row["responses"][stage].keys() else "VALUES"
            if stage == "select":
                select(event, parsed)
            else:
                article(parsed, selection, ())
            status, reason, failed_check = "OK", "OK", ""
        except Hold as exc:
            status, reason = "HELD", exc.reason
            if reason == "MODEL_ABSTAINED":
                failed_check = ""
        out_hash = (
            digest(raw_text.encode("utf-8", errors="surrogatepass"))
            if type(raw_text) is str
            else ""
        )
        return settle_usage(
            at, "DONE", status, reason, usage, out_hash=out_hash, failed_check=failed_check
        )

    if simulated:
        in_tok, out_tok = costs.EXAMPLE_TOKENS[stage]
        raw_text = json.dumps(row["responses"][stage], ensure_ascii=False)
        return finish(utc(clock.now()), raw_text, Usage(in_tok, out_tok, 0, 0, 0))

    try:
        reply = models.send_once(
            route,
            prompt_bytes.decode(),
            data,
            budget.max_outputs,
            api_key=key,
            bedrock_client=bedrock_client,
        )
    except Exception:
        return unknown(utc(clock.now()), "OUTCOME_UNKNOWN")
    at = utc(clock.now())
    if not isinstance(reply, models.WireReply):
        return unknown(at, "OUTCOME_UNKNOWN")
    try:
        text, usage = models.decode_reply(route, reply)
    except Hold:
        return unknown(at, "USAGE_UNKNOWN")
    except Exception:
        return unknown(at, "OUTCOME_UNKNOWN")
    if reply.status == 200:
        return finish(at, text, usage)

    decision = model_policy.classify_failure(
        provider, reply.status, reply.code, reply.retry_after, at
    )
    if usage is not None or decision.outcome == "CHARGED_FAILURE":
        return settle_usage(
            at,
            "CHARGED_FAILURE",
            "STOPPED" if decision.stop else "FAILED",
            decision.reason,
            usage,
            stop=decision.stop,
        )
    if decision.outcome == "UNKNOWN":
        return unknown(at, decision.reason)
    budget.settle(
        ticket,
        at,
        decision.outcome,
        retry_at=decision.retry_at,
        stop_route=decision.stop,
        reason=decision.reason,
    )
    wait = decision.outcome == "TEMPORARY_FAILURE" and ticket.number < 3 and not decision.stop
    return Report(
        "WAITING" if wait else "STOPPED", stage, route, decision.reason, None, 0, 0, False
    )
