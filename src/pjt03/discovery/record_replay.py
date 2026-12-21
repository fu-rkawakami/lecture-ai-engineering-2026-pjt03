"""Isolated model-release replay. No fetching, permissions, storage or publication."""

from dataclasses import dataclass
from datetime import date

from pjt03.common.clock import millis
from pjt03.common.config import Hold, Source, digest, encoded
from pjt03.editorial.events import Announcement, Event, Story

from .briefs import CURVE, LICENSE, _identity, release_window
from .parsers import durability
from .primary import evidence_hash
from .publisher_links import official_hit
from .publishers import publication_key
from .types import Invalid


@dataclass(frozen=True)
class Group:
    """One operator-reviewed announcement, with an exhaustive list of variants."""

    issuer: str
    day: str
    url: str
    models: tuple[str, ...]


def resolve_group(data, spec: Group, *, prior, excluded):
    """Return matching records in declared order. Never infer membership from URL alone."""
    try:
        through, hits = durability(data)
    except Invalid as exc:
        raise Hold("INVALID_RESPONSE") from exc
    url = publication_key(spec.url)
    aliases = {spec.url, url, url.rstrip("/"), url.rstrip("/") + "/"}
    names = {_identity(name) for name in spec.models}
    if (
        not 1 <= len(spec.models) <= 2
        or len(names) != len(spec.models)
        or spec.day > through
        or url.rstrip("/") in {publication_key(p).rstrip("/") for p in prior}
        or any(digest(encoded(("source", u))) in excluded for u in aliases)
    ):
        raise Hold("EVIDENCE_REQUIRED")
    labs = {_identity(h.signal) for h in hits if h.url == spec.url}
    labs.add(_identity(spec.issuer))
    found = {}
    ids = set()
    for hit, row in zip(hits, data["releases"], strict=True):
        if hit.external_id in ids:
            raise Hold("EVIDENCE_REQUIRED")
        ids.add(hit.external_id)
        if not hit.url or publication_key(hit.url) != url:
            if (
                hit.day in (None, spec.day)
                and (
                    _identity(hit.title) in names or (not hit.url and _identity(hit.signal) in labs)
                )
            ) or (hit.url and publication_key(hit.url).rstrip("/") == url.rstrip("/")):
                raise Hold("EVIDENCE_REQUIRED")
            continue
        if (
            not spec.issuer
            or official_hit(hit) != spec.issuer
            or hit.url != spec.url
            or hit.day != spec.day
            or hit.title not in spec.models
            or hit.title in found
            or row["id"] != hit.external_id
            or row["model"] != hit.title
            or row["lab"] != hit.signal
            or not row["note"].strip()
            or not row["note"].isprintable()
        ):
            raise Hold("EVIDENCE_REQUIRED")
        found[hit.title] = row
    if found.keys() != set(spec.models):
        raise Hold("EVIDENCE_REQUIRED")
    return tuple(found[name] for name in spec.models)


@dataclass(frozen=True)
class Replay:
    event: Event
    attribution: str


def prepare_replay(data, spec: Group, *, pins, prior, excluded, run_id: str) -> Replay:
    """Build a non-publishable test event from independently approved ID/note hashes.

    The caller owns the run permit and must recheck it before each model call.
    The referenced announcement is neither fetched nor represented as verified.
    """
    rows = resolve_group(data, spec, prior=prior, excluded=excluded)
    if (
        not run_id
        or data["url"] != "https://durabilitycurve.com/chart/"
        or data["license"] != f"CC BY 4.0 · {LICENSE}"
        or tuple((r["id"], digest(encoded(r["note"]))) for r in rows) != pins
    ):
        raise Hold("PERMISSION_CHANGED")
    day = date.fromisoformat(spec.day)
    title = " / ".join(spec.models)
    facts = tuple(
        f"{name} — {row['note']}" for name, row in zip(spec.models, rows, strict=True)
    ) + (f"The Durability Curveの公開記録日 {spec.day}、提供元 {spec.issuer}、対象 {title}。",)
    if len("\n".join(facts).encode()) > 3200:
        raise Hold("INPUT_TOO_LARGE")
    version = digest(encoded([spec.url, pins, facts, data["cite_as"], data["data_through"]]))
    announcement = Announcement(
        spec.issuer, title, day, title, " ".join(facts[:-1]), publisher="The Durability Curve"
    )
    # A conservative sort key only. No grant to use the record as today's news.
    story = Story(
        CURVE,
        title,
        millis(release_window(day)[0]),
        version,
        facts,
        announcement,
        Source("release_record", CURVE),
        evidence_hash(facts),
    )
    token = digest(encoded(["historical-test", run_id, publication_key(spec.url)]))
    if token in excluded:
        raise Hold("PURPOSE_DENIED")
    return Replay(
        Event(token, (story,), routes=("durability",)),
        f"{data['cite_as']} ｜ {CURVE} ｜ {LICENSE} ｜ 日本語で要約・編集",
    )
