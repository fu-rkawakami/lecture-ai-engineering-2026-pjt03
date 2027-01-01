"""Opt-in checks on the live releases.json response, separate from discovery Hits.

Callers supply the current trusted match verdict, never fields from a web request.
No network, storage, automatic approval or reprocessing of discovery metadata.
"""

import re
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pjt03.common.clock import EPOCH, JST, earliest, millis, utc
from pjt03.common.config import Hold, digest, encoded
from pjt03.daily.early import MAX_AGE, intake_age

from .parsers import durability
from .publisher_links import official_hit
from .runs import CURVE, Policy
from .types import Invalid, clean_url

FIELDS = ("id", "lab", "model", "day", "sourcing", "note", "source")
OPERATIONS = ("fetch", "metadata", "hash", "retain", "openai", "gemini", "draft", "publish")
LICENSE = "https://creativecommons.org/licenses/by/4.0/"


LISTINGS = "model-listings-v1"
CHART = "https://durabilitycurve.com/chart/"
CHART_LICENSE = f"CC BY 4.0 · {LICENSE}"


def release_window(day: date, zone: str | None = None) -> tuple[datetime, datetime]:
    """UTC half-open interval for a release day. Never turn it into a publication time."""
    try:
        if type(day) is not date:
            raise ValueError
        if zone is None:
            earliest, latest = timezone(timedelta(hours=14)), timezone(timedelta(hours=-12))
        else:
            earliest = latest = ZoneInfo(zone)
        start = utc(datetime.combine(day, time.min, earliest))
        end = utc(datetime.combine(day + timedelta(days=1), time.min, latest))
        if start >= end:
            raise ValueError
        return start, end
    except TypeError, ValueError, ZoneInfoNotFoundError, OverflowError:
        raise Hold("INVALID_RELEASE_DAY") from None


@dataclass(frozen=True)
class RecordDecision:
    """Trusted checks for one event. Only a unique, unblocked match may proceed."""

    record_id: str
    issuer: str
    model: str
    release: str
    action: str
    change_span: tuple[int, int]
    specific_change_verified: bool
    grant_id: str
    primary_status: str
    unambiguous: bool
    permitted_material: bool
    excluded: bool


@dataclass(frozen=True)
class Brief:
    decision: RecordDecision
    day: str
    source: str
    note: str = field(repr=False)
    data_through: str
    cite_as: str
    license: str
    observed_at: int
    scheduled_at: int
    dataset: str = field(init=False, default=CURVE)
    evidence_kind: str = field(init=False, default="release_record")
    provider: str = field(init=False, default="The Durability Curve")
    sourcing: str = field(init=False, default="primary")

    @property
    def members(self):
        return (self,)

    @property
    def event_id(self):
        # Same ID as a later primary approval referring to the same release URL.
        return digest(encoded(("source", self.source)))

    @property
    def version(self):
        return digest(encoded(asdict(self)))

    @property
    def credit(self):
        return (
            f"{self.provider}（{self.cite_as}、基準日 {self.data_through}、"
            f"ID {', '.join(m.decision.record_id for m in self.members)}、{self.dataset}）。"
            f"{self.license}（{LICENSE}）に基づき日本語で要約・編集。"
        )


@dataclass(frozen=True)
class FamilyBrief(Brief):
    """The first member plus its siblings, signed as one evidence version."""

    companions: tuple[Brief, ...]

    @property
    def members(self):
        return (self, *self.companions)


def grant_id(binding, rule):
    """Bind the permission to one operating scope. A new grant needs a new issued_at."""
    return digest(
        encoded(
            [
                "release-record-v1",
                binding["grant"],
                binding["purpose"],
                binding["discovery_plan"],
                rule,
            ]
        )
    )


class RecordHold(Hold):
    """Refine a stop for internal counts without changing the public hold code."""

    def __init__(self, reason, category):
        super().__init__(reason)
        self.category = category


def _dated(binding, plan):
    ends = binding["until"], plan["until"]
    return () if ends == (None, None) else ends


def _authorize(binding, decision, observed, now, scheduled):
    try:
        plan = binding["discovery_plan"]
        grants = binding["record_grants"]
        rule = grants[decision.grant_id]
        # A second current scope must be reconciled before using either permission.
        if any(
            key != decision.grant_id
            and other["dataset"] == CURVE
            and "revoked" not in other
            and other["issued_at"] <= now < other["until"]
            for key, other in grants.items()
        ):
            raise Hold("PERMISSION_DENIED")
        policy = Policy("durability", plan["policy_id"], plan["until"], plan["min_interval_s"])
        if decision.action == "listing" or "format" in rule:
            if not (
                decision.action == "listing"
                and rule.get("format") == LISTINGS
                and binding["purpose"] == "early"
                and rule["owner_approved"] is True
                and rule["provider_url"] == CHART
                and rule["basis"] == CHART
                and rule["license"] == CHART_LICENSE
                and "zone" not in rule
            ):
                raise Hold("PERMISSION_DENIED")
        if not (
            binding["purpose"] in ("daily", "early")
            and binding["grant"]
            and "paused" not in binding
            and "revoked" not in binding
            and "durability" in plan["routes"]
            and plan["metadata"] is True
            and policy.fingerprint == binding["discovery"]["durability"]
            and decision.grant_id == grant_id(binding, rule)
            and rule["dataset"] == CURVE
            and clean_url(rule["provider_url"]) == rule["provider_url"]
            and rule["fields"] == list(FIELDS)
            and rule["operations"] == list(OPERATIONS)
            and rule["release_day_verified"] is True
            and rule["terms_and_robots_checked"] is True
            and rule["license"].split()[:3] == ["CC", "BY", "4.0"]
            and clean_url(rule["basis"]) == rule["basis"]
            and "revoked" not in rule
            and all(
                type(n) is int and n > 0
                for n in (rule["issued_at"], rule["until"], *_dated(binding, plan))
            )
        ):
            raise Hold("PERMISSION_DENIED")
        if observed < rule["issued_at"]:
            raise RecordHold("PERMISSION_DENIED", "before_grant")
        if observed > now or observed > scheduled:
            raise Hold("PERMISSION_DENIED")
        if max(scheduled, now) >= earliest(rule["until"], binding["until"], plan["until"]):
            raise RecordHold("PERMISSION_DENIED", "expired")
    except AttributeError, KeyError, TypeError, Invalid:
        raise Hold("PERMISSION_DENIED") from None
    if (
        decision.primary_status != "UNREGISTERED"
        or decision.unambiguous is not True
        or decision.specific_change_verified is not True
        or decision.excluded is not False
        or decision.permitted_material is not True
    ):
        raise Hold("EVIDENCE_REQUIRED")
    return rule


def _fresh(day, zone, at, scheduled):
    due = (EPOCH + timedelta(milliseconds=scheduled)).astimezone(JST).date()
    actual = (EPOCH + timedelta(milliseconds=at)).astimezone(JST).date()
    max_age = intake_age(due) if due == actual else MAX_AGE
    start, end = release_window(date.fromisoformat(day), zone)
    if at < millis(end):
        raise RecordHold("OUTSIDE_WINDOW", "not_yet")
    if at > millis(start) + max_age:
        raise RecordHold("OUTSIDE_WINDOW", "stale")


def _identity(label):
    return " ".join(unicodedata.normalize("NFKC", label).casefold().split())


def prepare_brief(
    data, decision: RecordDecision, binding, *, observed_at, now, scheduled_at
) -> Brief:
    """Extract only the authorized row. No fallback on rejected or conflicting primaries."""
    observed, at, scheduled = map(millis, (observed_at, now, scheduled_at))
    rule = _authorize(binding, decision, observed, at, scheduled)
    if at > scheduled:
        raise Hold("OUTSIDE_WINDOW")
    try:
        through, hits = durability(data)
        matches = [
            (hit, row)
            for hit, row in zip(hits, data["releases"], strict=True)
            if hit.external_id == decision.record_id
        ]
        if len(matches) != 1:
            raise Hold("EVIDENCE_REQUIRED")
        hit, row = matches[0]
        if any(
            other.external_id != hit.external_id
            and (
                other.url == hit.url
                or (
                    _identity(other.signal) == _identity(hit.signal)
                    and _identity(other.title) == _identity(hit.title)
                    and other.day == hit.day
                )
            )
            for other in hits
        ):
            raise Hold("EVIDENCE_REQUIRED")
        if data["license"] != rule["license"] or clean_url(data["url"]) != rule["provider_url"]:
            raise Hold("PERMISSION_CHANGED")
        if not hit.day or hit.day > through:
            raise Hold("INVALID_RELEASE_DAY")
        _fresh(hit.day, rule.get("zone"), scheduled, scheduled)
        note = row["note"]
        span = decision.change_span
        if not (
            hit.kind == "primary"
            and hit.url
            and hit.signal == decision.issuer
            and hit.title == decision.model
            and (
                (
                    decision.action == "listing"
                    and official_hit(hit)
                    and decision.release == hit.title
                    and span == (0, len(note))
                )
                or (
                    decision.action in ("release", "update")
                    and re.search(r"\d", decision.release)
                    and re.search(
                        r"(?<![\d.])" + re.escape(decision.release) + r"(?![\d.])", hit.title
                    )
                )
            )
            and 0 < len(note) <= 4096
            and note.isprintable()
            and type(span) is tuple
            and len(span) == 2
            and all(type(n) is int for n in span)
            and 0 <= span[0] < span[1] <= len(note)
            and note[slice(*span)].strip()
            and note[slice(*span)].strip().casefold()
            not in {
                hit.title.casefold(),
                decision.release.casefold(),
                decision.action,
            }
        ):
            raise Hold("EVIDENCE_REQUIRED")
    except Hold:
        raise
    except AttributeError, KeyError, ValueError, TypeError:
        raise Hold("INVALID_RESPONSE") from None
    return Brief(
        decision,
        hit.day,
        hit.url,
        note,
        through,
        hit.attribution,
        data["license"],
        observed,
        scheduled,
    )


def check_publication(brief: Brief, decision: RecordDecision, binding, *, approved_version, now):
    """Use current evidence, current match and the evidence version bound to owner approval."""
    at = millis(now)
    if brief.version != approved_version or decision != brief.decision:
        raise Hold("EVIDENCE_CHANGED")
    rule = _authorize(binding, decision, brief.observed_at, at, brief.scheduled_at)
    for other in brief.members[1:]:
        _authorize(binding, other.decision, other.observed_at, at, other.scheduled_at)
    if at < brief.scheduled_at:
        raise Hold("OUTSIDE_WINDOW")
    for instant in (brief.scheduled_at, at):
        _fresh(brief.day, rule.get("zone"), instant, brief.scheduled_at)
