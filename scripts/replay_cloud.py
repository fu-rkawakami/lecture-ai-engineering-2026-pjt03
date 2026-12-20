"""Read one previously approved Google Cloud feed in memory. No credentials or publication."""

from collections import Counter
from datetime import date, datetime
from xml.etree.ElementTree import ParseError

from defusedxml.common import DefusedXmlException

from pjt03.discovery import cloud_notes as cloud
from pjt03.editorial import claims
from pjt03.editorial.checks import article
from pjt03.editorial.paper_pilot import checked_selection
from pjt03.editorial.selection import LECTURES, TOPICS, Hold

STAGES = ("select", "article", "check")


def sample(data: bytes, start: date, observed: datetime) -> tuple[cloud.Note, ...]:
    """At most two distinct release sections, latest first. Not a freshness grant."""
    if observed.utcoffset() is None:
        raise ValueError
    notes = []
    for when, anchor, html in cloud.entries(data):
        if when.date() < start or when > observed:
            continue
        try:
            sections = tuple(cloud._sections(html))
        except ValueError, ParseError, DefusedXmlException:
            # Never salvage a paragraph from an unsupported day.
            continue
        for title, product, release, facts in sections:
            notes.append(cloud.Note(title, product, release, when, facts, anchor))
    counts = Counter((n.product.casefold(), n.release) for n in notes)
    valid = (n for n in notes if n.facts and counts[n.product.casefold(), n.release] == 1)
    return tuple(sorted(valid, key=lambda n: (-n.when.timestamp(), n.title))[:2])


def evaluate(event, invoke, grant, banned):
    """Same validators as the daily editor, stopping before questions, retries and enqueue."""
    summary = {"stage": "select"}
    try:
        selected = checked_selection(
            event, invoke(event, "select", lectures=LECTURES, topics=TOPICS)
        )
        if not selected.included:
            return dict(summary, state="EXCLUDED")
        summary.update(stage="article", lecture=selected.primary)
        draft = article(
            invoke(event, "article", selection=claims.selection_data(selected)), selected, banned
        )
        summary.update(stage="check")
        grants = (grant,)
        result = invoke(
            event,
            "check",
            reference=claims.reference(selected, draft, grants),
            sentences=claims.sentences(draft),
            criteria=claims.criteria(selected),
        )
        try:
            proof = claims.verify_claims(draft, selected, grants, result)
        except Hold as exc:
            summary["check_origin"] = "judge" if isinstance(exc, claims.JudgeHold) else "validation"
            raise
        return dict(summary, state="VERIFIED", claims=len(proof.claims))
    except Hold as exc:
        return dict(summary, state="HELD", reason=exc.reason)
