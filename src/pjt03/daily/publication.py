"""Prepare one issue and its transactional writes, without accessing the store."""

from collections.abc import Iterable
from datetime import date, datetime, time, timedelta

from pjt03.common.clock import millis, morning_times
from pjt03.common.config import digest, encoded
from pjt03.daily.approval import applies, approved_attachment, is_approved, question_approval
from pjt03.daily.early import MAX_AGE, is_fact_replay, publication_age
from pjt03.editorial.selection import ISSUE_LIMIT, publication_rank

ISSUE = "ISSUE"
_SNAPSHOT = "publication_snapshot"
_CAPPED = 1
_ALL_APPROVED = 2
_WAITING = ("APPROVED", "READY", "RECHECK", "REWRITE", "HELD")
_METRICS = ("approved_at_cutoff", "publishable_at_release", "publication_limit")


def _rank(row, scheduled_at):
    item = row["item"]
    return publication_rank(
        scheduled_at=scheduled_at,
        strength=item["strength"],
        deadline=row.get("deadline"),
        multi_route=row.get("multi_route", False),
        published_at=row["published_at"],
        url=item["url"],
        event_id=row["sk"],
    )


def _expires_at(row, day) -> int:
    # The freshness limit is inclusive, the response deadline exclusive.
    aged_out = row["published_at"] + publication_age(row, day) + 1
    return min(aged_out, row.get("deadline") or aged_out)


def _reaches(row, day) -> bool:
    """Whether the issue of this day may hold the draft at all, whatever its approval."""
    due, key = row["due"], day.isoformat()
    # A reviewed-facts approval applies only to its original edition, even
    # if the source is still fresh and the first morning run was missed.
    if due > key or (due != key and is_fact_replay(row)):
        return False
    return not row.get("carry_until") or day <= date.fromisoformat(due) + timedelta(days=1)


def in_issue(row, at: datetime, approved_at: int) -> bool:
    """The issue's date rules for an approval given at that time. Ranking and seal are separate."""
    day = at.date()
    return (
        _reaches(row, day)
        and approved_at <= millis(morning_times(day)[1])
        and row["published_at"] <= millis(at) < _expires_at(row, day)
    )


def _is_nonneg_int(value: object) -> bool:
    return type(value) is int and value >= 0


def _version_token(grant: str, day: str, event_id: str, seal: str) -> str:
    return digest(encoded(["publication-version-v1", grant, day, event_id, seal]))


def _snapshot_digest(grant, day, cutoff, snapshot):
    return digest(encoded(["publication-snapshot-v1", grant, day, cutoff, snapshot]))


def named(value):
    """Whether this can identify anything. Its form is not limited here."""
    return isinstance(value, str) and bool(value.strip())


def _iso_day(value):
    """Whether this is a real calendar day in YYYY-MM-DD form."""
    if type(value) is not str:
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _places(issue):
    """Each place as (article, seal), False for what cannot be read, or None without places."""
    ids = issue.get("ids")
    # The first issues were saved with neither seals nor a snapshot.
    first = "seals" not in issue and _SNAPSHOT not in issue
    seals = ids if first else issue.get("seals")
    if not isinstance(ids, list) or not isinstance(seals, list) or len(ids) != len(seals):
        return None
    return [
        (named(key) and key, None if first else named(seal) and seal)
        for key, seal in zip(ids, seals, strict=True)
    ]


def issue_entries(issue):
    """The articles this issue names, each with its seal, or None if that cannot be told."""
    places = _places(issue)
    if places is None or any(False in place for place in places):
        return None
    return places if len({key for key, _ in places}) == len(places) else None


def names_article(issue, row):
    """Whether this issue published this article: its day, its place and the approved version.

    Another place that cannot be read says nothing against this one.
    """
    places, rank, first = _places(issue), row.get("rank"), row.get("published_revision")
    if not places or type(rank) is not int or not 0 < rank <= len(places):
        return False
    key, seal = places[rank - 1]
    if _SNAPSHOT not in issue and "published_revision" not in row:
        first = row["revision"]  # It was not recorded before the snapshots were.
    return (
        issue.get("grant") == row["grant"]
        and _iso_day(issue.get("sk"))
        and issue["sk"] == row["listed"]
        and [k for k, _ in places].count(row["sk"]) == 1
        and key == row["sk"]
        and seal in (None, row["seal"])
        and type(first) is int
        and 0 < first <= row["revision"]
    )


def publication_metrics(issue):
    """Compare the issued versions with the original selection, independent of later edits."""
    empty = dict.fromkeys((*_METRICS, "publication_integrity"))
    unknown = dict(empty, publication_integrity="UNKNOWN")
    if not issue:
        return empty
    if _SNAPSHOT not in issue:
        clear = named(issue.get("grant")) and issue_entries(issue) is not None
        return empty if clear else unknown
    saved = issue[_SNAPSHOT]
    if not isinstance(saved, dict) or saved.get("version") not in (_CAPPED, _ALL_APPROVED):
        return unknown
    snapshot = saved.copy()
    signature = snapshot.pop("digest", None)
    grant, day, cutoff = issue.get("grant"), issue.get("sk"), issue.get("cutoff")
    if not named(grant) or not isinstance(day, str) or type(cutoff) is not int:
        return unknown
    counts = {field: snapshot.get(field) for field in _METRICS}
    approved, expected = snapshot.get("approved"), snapshot.get("expected")
    eligible = counts["publishable_at_release"]
    if not _is_nonneg_int(eligible) or not _is_nonneg_int(counts["approved_at_cutoff"]):
        return unknown
    limit = counts["publication_limit"]
    if snapshot["version"] == _ALL_APPROVED:
        if "publication_limit" not in snapshot or limit is not None:
            return unknown
        target = eligible
    elif _is_nonneg_int(limit):
        target = min(eligible, limit)
    else:
        return unknown
    if (
        not isinstance(approved, list)
        or not isinstance(expected, list)
        or not all(isinstance(v, str) for v in approved + expected)
        or not len(set(approved)) == len(approved) == counts["approved_at_cutoff"]
        or counts["publishable_at_release"] > len(approved)
        or len(expected) != target
        or not set(expected).issubset(approved)
        or len(set(expected)) != len(expected)
        or signature != _snapshot_digest(grant, day, cutoff, snapshot)
    ):
        return unknown

    ids, seals = issue.get("ids"), issue.get("seals")
    if (
        not isinstance(ids, list)
        or not isinstance(seals, list)
        or len(ids) != len(seals)
        or not all(isinstance(v, str) for v in ids + seals)
    ):
        return dict(counts, publication_integrity="UNKNOWN")
    published = [_version_token(grant, day, k, seal) for k, seal in zip(ids, seals, strict=True)]
    ranked = iter(expected)
    if set(published).difference(approved):
        status = "UNAPPROVED"
    elif published == expected:
        status = "OK"
    elif not published:
        status = "MISSING"
    elif len(published) < len(expected) and all(token in ranked for token in published):
        status = "PARTIAL"
    else:
        status = "MISMATCH"
    return dict(counts, publication_integrity=status)


def published_day(row, grant):
    """The day this article was published under this grant, or None.

    An article that was hidden or archived since then was published all the same. So was one
    whose state is unknown by now, because only a publication gives it that day.
    """
    day, state = row.get("listed"), row.get("state")
    published = state in ("PUBLISHED", "HIDDEN") or not named(state)
    return day if named(day) and published and row.get("grant") == grant else None


def pending_count(issue):
    """How many drafts were still waiting, or None if a morning without articles cannot tell."""
    number = issue.get("pending")
    return number if _is_nonneg_int(number) else None


def read_issue(issue, had_article):
    """The articles of an issue and its metrics, compared with the articles of its own day.

    An issue without articles is not believed if one of its grant was published on that day.
    What is known to be missing stays so, with the numbers that show it. And without knowing
    what was still waiting or undone, no article is a number, but not a complete morning.
    """
    entries, metrics = issue_entries(issue), publication_metrics(issue)
    if not issue and had_article:
        return None, dict(metrics, publication_integrity="UNKNOWN")
    if entries == [] and had_article:
        if metrics["publication_integrity"] != "MISSING":
            metrics = dict(dict.fromkeys(metrics), publication_integrity="UNKNOWN")
        return None, metrics
    told = pending_count(issue) is not None and type(issue.get("partial")) is bool
    if entries == [] and issue and not told and metrics["publication_integrity"] in (None, "OK"):
        metrics = dict(metrics, publication_integrity="UNKNOWN")
    return entries, metrics


def prepare_issue(
    rows: Iterable[dict],
    night: dict,
    now: datetime,
    grant: str,
    *,
    limit: int | None = ISSUE_LIMIT,
    target: dict | None = None,
    real_at: int | None = None,
) -> tuple[dict, list]:
    """Consume eligible row snapshots. Persist the returned changes together or not at all.

    `now` dates the issue. `real_at` only ends the approvals given for a pinned `target`.
    """
    if limit is not None and not _is_nonneg_int(limit):
        raise ValueError("limit must be a nonnegative int or None")
    day = now.date()
    key = day.isoformat()
    release, close = morning_times(day)
    cutoff = millis(close)
    at = millis(now)
    # Rebuild if any candidate can change state, even outside the selected slots.
    recheck_at = millis(release + timedelta(days=1))
    attachment_end = millis(release + timedelta(minutes=15))
    ready = []
    attachments = []
    approved_tokens: set[str] = set()
    pending = stale = candidates = 0
    unclear = False
    for row in rows:
        owned, state = named(row.get("grant")), row.get("state")
        if not owned or not named(state):
            # Nobody could decide on it. A morning without articles must not pass over it.
            waiting = "listed" not in row and (not named(state) or state in _WAITING)
            if waiting and _reaches(row, day):
                expires_at = _expires_at(row, day)
                if row["published_at"] <= at < expires_at:
                    recheck_at = min(recheck_at, expires_at)
                    # It is not counted without its grant. The morning is not complete then.
                    pending += owned
                    unclear = unclear or not owned
            continue
        if attachment := approved_attachment(row):
            if (
                not attachment["activated_revision"]
                and attachment["scheduled_for"] == key
                and applies(attachment, target, key, real_at)
                and now.time() < time(7, 15)
                and attachment["approved_at"] <= cutoff
                and (not row.get("deadline") or row["deadline"] > at)
            ):
                recheck_at = min(recheck_at, attachment_end, row.get("deadline") or attachment_end)
                row = row.copy()
                row["question_approval"] = question_approval(
                    row,
                    attachment["approved_at"],
                    key,
                    activated_revision=row["revision"] + 1,
                    approval=attachment.get("approval"),
                )
                attachments.append(row)
            continue
        if not _reaches(row, day):
            continue
        if (
            (row["due"] == key or row["due"] < key and row["state"] in ("APPROVED", "READY"))
            and row.get("ready_at", 0) <= cutoff
            and not row.get("listed")
            and row["published_at"] <= cutoff < _expires_at(row, day)
        ):
            candidates += 1
        if row["state"] not in _WAITING:
            continue
        expires_at = _expires_at(row, day)
        approved_at = row.get("approved_at")
        try:
            approved_valid = (
                row["state"] == "APPROVED"
                and type(row.get("sk")) is str
                and type(approved_at) is int
                and approved_at <= cutoff < expires_at
                and applies(row, target, key, real_at)
                and is_approved(row)
            )
        except KeyError, TypeError, ValueError, AttributeError:
            # An unusable historic version must not block the rest of the morning issue.
            if row["published_at"] <= at < expires_at:
                raise
            approved_valid = False
        if approved_valid:
            approved_tokens.add(_version_token(grant, key, row["sk"], row["seal"]))
        if at < row["published_at"]:
            recheck_at = min(recheck_at, row["published_at"])
            stale += 1
            continue
        if at >= expires_at:
            stale += 1
            continue
        recheck_at = min(recheck_at, expires_at)
        if not approved_valid:
            pending += 1
        else:
            ready.append(row)
    scheduled_at = millis(release)
    ready.sort(key=lambda r: _rank(r, scheduled_at))
    boundary = len(ready) if limit is None else limit
    selected = [r.copy() for r in ready[:boundary]]
    replay_overflow = sum(is_fact_replay(r) for r in ready[boundary:])
    # A week-version draft can use its original freshness window only once more.
    tomorrow = day + timedelta(days=1)
    age_overflow = sum(
        publication_age(r, day) > MAX_AGE
        and (
            r["due"] < key
            or r["published_at"] + publication_age(r, tomorrow)
            < millis(release + timedelta(days=1))
        )
        for r in ready[boundary:]
    )
    for rank, row in enumerate(selected, 1):
        row.update(state="PUBLISHED", listed=key, rank=rank, published_revision=row["revision"] + 1)
    partial = unclear or night.get("state") != "DONE" or night.get("grant") != grant
    expected = [_version_token(grant, key, r["sk"], r["seal"]) for r in selected]
    approved = sorted(approved_tokens)
    snapshot = dict(
        version=_ALL_APPROVED if limit is None else _CAPPED,
        approved_at_cutoff=len(approved),
        publishable_at_release=len(ready),
        publication_limit=limit,
        expected=expected,
        approved=approved,
    )
    snapshot["digest"] = _snapshot_digest(grant, key, cutoff, snapshot)
    issue = dict(
        pk=ISSUE,
        _recheck_at=recheck_at,  # consumed before the transaction, never persisted
        sk=key,
        at=at,
        grant=grant,
        ids=[r["sk"] for r in selected],
        seals=[r["seal"] for r in selected],
        pending=pending,
        candidates=candidates,
        cutoff=cutoff,
        stale=stale,
        carry=len(ready) - len(selected) - replay_overflow - age_overflow,
        partial=partial,
        publication_snapshot=snapshot,
    )
    if target:
        issue["target"] = target
    if age_overflow:
        issue["age_overflow"] = age_overflow
    if replay_overflow:
        issue["replay_overflow"] = replay_overflow
    if attachments:
        issue["question_updates"] = [row["sk"] for row in attachments]
    return issue, selected + attachments
