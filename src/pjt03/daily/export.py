"""Offline cs.CL metadata projection for evaluation.order. Never invent a comparison set."""

from datetime import datetime

from pjt03.adapters.dynamo import Store
from pjt03.collection.feed import ARXIV_ABS_PATH
from pjt03.common.clock import CANDIDATE_END, CANDIDATE_START, millis
from pjt03.common.config import digest, encoded
from pjt03.daily.harvest import EXTENDED_END, HarvestError
from pjt03.daily.inbox import candidate_metadata
from pjt03.daily.policy import Permit


def _project(meta, at, end):
    version = meta["version"]
    match = ARXIV_ABS_PATH.fullmatch("/abs/" + version)
    published, fetched = meta["published_at"], meta["fetched_at"]
    if (
        match is None
        or match["version"] is None
        or meta["url"] != "https://arxiv.org/abs/" + version
        or type(published) is not int
        or type(fetched) is not int
        or not millis(CANDIDATE_START) <= published < end
        or not published <= fetched <= at
    ):
        raise HarvestError("RECOVERY_UNAVAILABLE")
    base = "https://arxiv.org/abs/" + match["paper_id"]
    event = digest(encoded(("source", base)))
    if meta["event_id"] != event:
        raise HarvestError("RECOVERY_UNAVAILABLE")
    return dict(
        canonical_url=base,
        event=event,
        version_id=version,
        source="arxiv_cs_cl",
        language="und",  # cs.CL is a subject, not a language.
        primary=True,
        published_at=published,
        fetched_at=fetched,
        usable=True,
        model_used=False,
    )


def candidate_input(store: Store, permit: Permit, now: datetime) -> dict:
    """Return the private order template. Attach actual comparison and development records."""
    if permit.purpose != "candidate" or store.settings.purpose != "candidate":
        raise HarvestError("PURPOSE_DENIED", block=True)
    permit.check(now)
    at = millis(now)
    end = millis(EXTENDED_END if permit.extended else CANDIDATE_END)
    rows = candidate_metadata(store, permit.grant)
    selected = []
    for meta in rows:
        row = _project(meta, at, end)
        if row["event"] not in permit.excluded:
            selected.append(row)
    selected.sort(key=lambda r: (r["canonical_url"], r["published_at"], r["version_id"]))
    permit.check(now)
    return dict(
        sources=["arxiv_cs_cl"],
        extended=permit.extended,
        excluded_count=len(rows) - len(selected),
        development=[],
        candidates=selected,
    )
