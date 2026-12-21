"""Shared release identity checks and isolated replay. No fetching or storage."""

import re
from dataclasses import dataclass
from datetime import date, timedelta

from pjt03.common.clock import millis
from pjt03.common.config import Hold, Source, digest, encoded
from pjt03.editorial.events import Announcement, Event, Story

from .briefs import CURVE, LICENSE, _identity, release_window
from .parsers import durability
from .primary import evidence_hash
from .publisher_links import collision_names, official_hit
from .publishers import publication_key
from .types import Invalid


@dataclass(frozen=True)
class Group:
    """An announcement to check against the complete set of records."""

    issuer: str
    day: str
    url: str
    models: tuple[str, ...]


_MONTHS = {
    label: index
    for index, name in enumerate(
        "January February March April May June July August September October November December".split(),
        start=1,
    )
    for label in (name, name[:3], f"{index:02d}")
}


def _other_month(label: str, target: str) -> bool:
    """Only rule out a collision. Never supply a missing publication day."""
    if match := re.fullmatch(r"([A-Z][a-z]{2,8}) ([0-9]{4})", label):
        month, year = match.groups()
    elif match := re.fullmatch(r"([0-9]{4})-([0-9]{2})", label):
        year, month = match.groups()
    else:
        return False
    if month not in _MONTHS or year == "0000":
        return False
    try:
        day = date.fromisoformat(target)
        # An announcement near midnight can have different local dates.
        possible = {
            (d.year, d.month) for d in (day - timedelta(days=1), day, day + timedelta(days=1))
        }
    except ValueError, OverflowError:
        return False
    return (int(year), _MONTHS[month]) not in possible


def resolve_group(data, spec: Group, *, prior, excluded, max_models=2):
    """Return matching records in declared order. Never infer membership from URL alone."""
    try:
        through, hits = durability(data)
    except Invalid as exc:
        raise Hold("INVALID_RESPONSE") from exc
    url = publication_key(spec.url)
    aliases = {spec.url, url, url.rstrip("/"), url.rstrip("/") + "/"}
    names = {_identity(name) for name in spec.models}
    if (
        not 1 <= len(spec.models) <= max_models
        or len(names) != len(spec.models)
        or spec.day > through
        or url.rstrip("/") in {publication_key(p).rstrip("/") for p in prior}
        or any(digest(encoded(("source", u))) in excluded for u in aliases)
    ):
        raise Hold("EVIDENCE_REQUIRED")
    labs = {_identity(h.signal) for h in hits if h.url == spec.url}
    labs.update(_identity(name) for name in collision_names(spec.issuer))
    found = {}
    ids = set()
    for hit, row in zip(hits, data["releases"], strict=True):
        if hit.external_id in ids:
            raise Hold("EVIDENCE_REQUIRED")
        ids.add(hit.external_id)
        if not hit.url or publication_key(hit.url) != url:
            # A different unlinked model from a known other month is not
            # a possible variant of this announcement. Keep unknown dates closed.
            same_model = _identity(hit.title) in names
            unlinked = not hit.url and _identity(hit.signal) in labs
            if hit.url and publication_key(hit.url).rstrip("/") == url.rstrip("/"):
                raise Hold("EVIDENCE_REQUIRED")
            if hit.day in (None, spec.day) and (
                same_model
                or (unlinked and (hit.day is not None or not _other_month(row["date"], spec.day)))
            ):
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
