"""Compare dated Google Cloud sections before selection, without pooling evidence."""

import re
from collections import defaultdict
from datetime import timedelta

from pjt03.common.config import digest, encoded
from pjt03.discovery.bulletins import GCP, identity

# Only normalize explicit availability statements. Keep the entire feature label
# (including the exact version) and every qualification following the stage.
_STAGE = r"(?P<stage>generally available|general availability|GA|public preview|preview)"
_NAME = r"(?P<name>[A-Za-z0-9][A-Za-z0-9 .+_:/()-]{2,139}?)"
_TAIL = r"(?P<tail>[\s,.:;!(].*|)$"
_FORMS = (
    re.compile(
        rf"(?:(?:we are )?announcing (?:the )?)?{_STAGE} of {_NAME}(?P<tail>[.!](?: .*|)|)$", re.I
    ),
    re.compile(
        rf"{_NAME} (?:is |are |has |have )?(?:now )?(?:in |reached |available in )?{_STAGE}{_TAIL}",
        re.I,
    ),
)
_SCOPE = re.compile(r"\s+(?:for|in|with|on|to|under|via|within|except|only)\s+", re.I)
# A version and a generic heading (e.g. "Client Library") do not
# identify the product across sections. Prefer a hold for unfamiliar names.
_NAMED = re.compile(
    r"^(?:Support for )?(?:Google Cloud )?"
    r"(?:Gemini|Claude|BigQuery|Bigtable|Spanner|AlloyDB|Vertex AI)\b"
)
_VERSION = re.compile(r"\bv?\d+(?:\.\d+)+\b", re.I)
_KIND = re.compile(r"^(?:Feature|Announcement|Change)\s+")


def _statement(facts):
    if len(facts) != 2:
        return None
    text = _KIND.sub("", facts[1])
    for pattern in _FORMS:
        if match := pattern.fullmatch(text):
            break
    else:
        return None
    if re.match(r"\s+of\b", match["tail"], re.I):
        # Unknown introductory prose must not become the name of a product.
        return None
    label = match["name"].strip()
    # Split before removing qualifications, or "A for plan X and B"
    # would lose B from both the current comparison and the saved hints.
    parts = re.split(r"( (?:and|or) )", label, flags=re.I)
    names = []
    scoped = False
    for i in range(0, len(parts), 2):
        if scoped and not (_NAMED.search(parts[i]) or _VERSION.search(parts[i])):
            # "Enterprise and Business plans" supplies no second product.
            continue
        prefix = re.match(r"support for ", parts[i], re.I)
        qualifier = _SCOPE.search(parts[i], prefix.end() if prefix else 0)
        scoped = qualifier is not None
        if names:
            names.append(parts[i - 1])
        names.append(parts[i][: qualifier.start()] if scoped else parts[i])
    target = "".join(names)
    if not re.search("[A-Za-z]", target):
        return None
    stage = match["stage"].lower()
    stage = "ga" if stage in ("ga", "generally available", "general availability") else stage
    return target, stage, target != label, match["tail"], text


def specialized(row):
    """A dedicated model ID includes its availability stage, not just its name."""
    statement = _statement(row["facts"])
    if not statement or not re.search(r"\b(?:Gemini|Claude) ", statement[-1], re.I):
        return None
    target, stage, _, suffix, _ = statement
    # A model receipt cannot prove additional conditions or distinguish
    # Preview from Public Preview. Only a bare, versioned GA is conclusive.
    key, value, *_ = signature(row["day"], row["facts"])
    exact = stage == "ga" and value is not None and suffix.strip() in ("", ".", "(GA)", "(GA).")
    return row["day"], target, "GA" if stage == "ga" else "Preview", key, exact, suffix


def signature(day, facts):
    """Return a comparison bucket and a stricter equality key. Never infer missing facts."""
    statement = _statement(facts)
    if not statement:
        return None
    target, stage, qualifier, suffix, text = statement

    def hint(name, phase=stage):
        bucket = "preview" if phase == "public preview" else phase
        # Normalize only for finding potential matches. Equality still uses
        # the full label. Keep compound members as review-only fingerprints.
        name = re.sub(r"^(?:the |support for )", "", name.casefold())
        name = re.sub(r" models?$", "", name)
        return digest(encoded(["gcp-availability-v1", day, name, bucket]))

    key = hint(target)
    hints = {hint(part) for part in re.split(r" (?:and|or) ", target, flags=re.I)}
    # A later explicit launch can have a different stage. It is a review
    # hint only, never a reason for treating two entire sections as equal.
    for sentence in re.split(r"(?<=[.!?])\s+", suffix):
        if later := _statement((facts[0], sentence.strip())):
            name, phase, *_ = later
            for part in re.split(r" (?:and|or) ", name, flags=re.I):
                if _NAMED.search(part) or _VERSION.search(part):
                    hints.add(hint(part, phase))
    members = sorted(hints - {key})
    # Short generic terms, negations and scoped statements are review hints only.
    tail = suffix.strip().removesuffix(".").strip()
    tail = re.sub(r"^\(GA\)(?:\.\s*|$)", "", tail) if stage == "ga" else tail
    if (
        qualifier
        or members
        or not _VERSION.search(target)
        or not _NAMED.search(target)
        or re.search(r"\b(?:and|or)\b", target, re.I)
        or re.search(r"\b(?:not|no|never|except|only|unless)\b", text, re.I)
        or (tail and not suffix.startswith(". "))
    ):
        return key, None, *members
    return key, digest(encoded([target, stage, tail]))


def _history(desk, day):
    # Only use this ledger. Legacy evidence is usable until its existing expiry.
    from pjt03.common.clock import millis
    from pjt03.daily.early import evidence_end

    days = {(day - timedelta(days=n)).isoformat() for n in range(8)}
    seen = defaultdict(set)
    now = millis(desk.now()) // 1000
    for last in days:
        marker = desk.store.get("BULLETINS", last)
        if marker.get("grant") == desk.permit.grant and marker.get("state") == "DONE":
            for key in marker.get("overlap_groups", ()):
                seen[key].add(None)
    for row in desk.store.query("NEWS", ""):
        if row.get("grant") != desk.permit.grant or (
            row.get("due") not in days and row.get("listed") not in days
        ):
            continue
        rights = row.get("release", {}).get("rights", {})
        if rights.get("bulletin") != "gcp":
            continue
        pair = rights.get("availability")
        if not pair and row.get("evidence", {}).get("facts") and now < evidence_end(row):
            pair = signature(rights.get("source_date"), row["evidence"]["facts"])
        if pair:
            seen[pair[0]].add(pair[1])
            for member in pair[2:]:
                seen[member].add(None)
    return seen


def compare(desk, day, rows, excluded, uncertain):
    """Fold exact siblings; keep undecidable candidates in the expiring review cache."""
    buckets = defaultdict(dict)
    members = defaultdict(set)
    owners = defaultdict(set)
    for row in rows:
        if pair := signature(row["day"], row["facts"]):
            key, value, *other = pair
            buckets[key][identity(row)] = (row, value)
            members[key].update(other)
            for hint in (key, *other):
                owners[hint].add(key)
    if not buckets:
        return rows, []
    seen = _history(desk, day)
    for key in uncertain:
        seen[key].add(None)
    # A joint announcement can overlap a standalone one or another joint
    # announcement. Hold every affected bucket before choosing any lead.
    for hint, groups in owners.items():
        for group in groups:
            if len(groups) > 1 or (group != hint and hint in seen):
                seen[group].add(None)
    omit, kept, held = set(), {}, []
    for key, candidates in buckets.items():
        previous = seen.get(key, set())
        blocked = {eid for eid in candidates if excluded(eid)}
        available = sorted(candidates.keys() - blocked)
        if not available:
            continue
        values = {value for _, value in candidates.values()} | previous
        if len(candidates) + len(previous) > 1:
            if None in values or len(values) != 1:
                for eid in available:
                    held.append(
                        dict(
                            reason="REVIEW_OVERLAP",
                            group=key,
                            members=sorted(members[key]),
                            candidate=candidates[eid][0],
                        )
                    )
                omit.update(available)
                continue
            if blocked or previous:
                omit.update(available)
                continue
        lead, *siblings = available
        row, value = candidates[lead]
        saved = dict(row, availability=[key, value, *sorted(members[key])])
        if siblings:
            # One verified day URL, distinct section labels. Keep the lead facts unchanged.
            saved["sections"] = list(dict.fromkeys(candidates[e][0]["product"] for e in available))
        kept[lead] = saved
        omit.update(siblings)
    return [kept.get(identity(r), r) for r in rows if identity(r) not in omit], held


def references(rights, url):
    """The feed verifies one anchor per day, not a unique link per heading."""
    sections = rights.get("sections")
    document = rights.get("fulltext", {}).get("url")
    if document and document != url:
        primary = references({k: v for k, v in rights.items() if k != "fulltext"}, url)
        if not primary:
            primary = [
                dict(
                    issuer="Google Cloud", url=url, kind="official", published=rights["source_date"]
                )
            ]
        return [*primary, dict(issuer="Google Cloud（公式文書）", url=document, kind="official")]
    if rights.get("bulletin") != "gcp" or not sections or not url.startswith(GCP + "#"):
        return []
    return [
        dict(
            issuer=f"Google Cloud（{name}）",
            url=url,
            kind="official",
            published=rights["source_date"],
        )
        for name in sections
    ]
