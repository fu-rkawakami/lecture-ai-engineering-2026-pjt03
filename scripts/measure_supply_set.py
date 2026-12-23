"""Compare product-source extraction on the same sealed development inventory.

Call measure(manifest, gcp=..., cloud=..., curve=...) with in-memory feed bytes.
No network, stored text, model calls or permission changes. This tests recognition
of the frozen fields, not scheduling, publication rights or editorial quality.
The original general-feed checksum covers each h3 section, excluding its h2 label.
"""

import json
from collections import Counter, defaultdict
from xml.etree.ElementTree import Element, SubElement

from pjt03.common.config import Hold, digest, encoded
from pjt03.daily.harvest import _early_exclusion
from pjt03.discovery import cloud_notes
from pjt03.discovery.briefs import CHART, CHART_LICENSE, FIELDS, LISTINGS
from pjt03.discovery.bulletins import gcp_rows
from pjt03.discovery.parsers import durability
from pjt03.evaluation import flag, require
from pjt03.evaluation.regression import _manifest, separation_check
from pjt03.operations import record_updates


def _product_entries(raw, days):
    for when, _, html in cloud_notes.entries(raw):
        day = when.date().isoformat()
        if day not in days:
            continue
        for title, product, stage, facts in cloud_notes._sections(
            html, include_heading=True, include_claude=True
        ):
            checksum = digest(encoded([title, *facts])) if facts else None
            yield ("cloud", day, f"{product} {stage}"), (checksum, bool(facts))


def _general_entries(raw):
    for r in gcp_rows(raw):
        ref = f"gcp/{r['day']}/{r['index']}"
        yield ("gcprss", r["day"], ref), (r["checksum"], r["eligible"] is True)


def _records(raw, rule, ids):
    data = json.loads(raw)
    through, hits = durability(data)
    urls = Counter(record_updates._url_key(h.url) for h in hits if h.url)
    unique = Counter(h.external_id for h in hits)
    if rule and rule.get("format") == LISTINGS:
        require(data["license"] == CHART_LICENSE and data["url"] == CHART)
    for hit, row in zip(hits, data["releases"], strict=True):
        if hit.external_id not in ids:
            continue
        checksum = digest(encoded({f: row.get(f) for f in FIELDS}))
        ok = False
        # Only singleton updates. Do not silently treat a shared URL as a release.
        if (
            rule is not None
            and "revoked" not in rule
            and hit.kind == "primary"
            and hit.day
            and hit.day <= through
            and hit.url
            and unique[hit.external_id] == 1
            and urls[record_updates._url_key(hit.url)] == 1
        ):
            try:
                decision = record_updates.match(hit, row["note"], "offline", rule)
                ok = decision.specific_change_verified is True
            except Hold:
                pass
        yield ("curve", hit.day, hit.external_id), (checksum, ok)


def _counts():
    return dict(total=0, missing=0, ambiguous=0, changed=0, matched=0, before=0, after=0)


def measure(manifest, *, gcp: bytes, cloud: bytes, curve: bytes, curve_rule=None):
    """Compare Google product feed alone with additional GCP and optional Curve rules.

    Count every product-source pin including weak examples. Missing/changed rows
    and ambiguous source references remain in the denominator. arXiv is out of scope.
    """
    cases = _manifest(manifest)["cases"]
    rows = [r for r in cases if r["source"] != "arxiv"]
    require(rows)
    days = {r["day"] for r in rows if r["source"] == "cloud"}
    ids = {r["ref"] for r in rows if r["source"] == "curve"}
    seen = defaultdict(list)
    for entries in (
        _product_entries(cloud, days),
        _general_entries(gcp),
        _records(curve, curve_rule, ids),
    ):
        for key, result in entries:
            seen[key].append(result)
    total = _counts()
    by_source = defaultdict(_counts)
    by_group = defaultdict(_counts)
    for row in rows:
        source = row["source"]
        hits = seen[source, row["day"], row["ref"]]
        if not hits:
            status = "missing"
        elif len(hits) > 1:
            status = "ambiguous"
        elif hits[0][0] != row["input_sha256"]:
            status = "changed"
        else:
            status = "matched"
        for counts in (total, by_source[source], by_group[row["group"]]):
            counts["total"] += 1
            counts[status] += 1
            if status == "matched" and hits[0][1]:
                counts["before"] += int(source == "cloud")
                counts["after"] += 1
    return dict(
        inventory=len(cases),
        arxiv_out_of_scope=len(cases) - len(rows),
        curve_rule_provided=curve_rule is not None,
        product_sources=total,
        by_source=dict(by_source),
        by_group=dict(by_group),
    )


def _paper_scope(row, check):
    # Only the subject gate can be replayed. Neutral inputs for the unobserved
    # RSS date and announcement type must not be interpreted as evidence of arrival.
    item = Element("item")
    SubElement(item, "category").text = row["primary"]
    if row["includes_cl"]:
        SubElement(item, "category").text = "cs.CL"
    return check(item, {"announce_type": "new", "source_version": "v1"}, True) is None


def measure_papers(
    manifest, *, sources, development_papers, previous_records, previous_check, baseline
):
    """Audit the separate arXiv stratum. No claim about eligibility for generation.

    Pass the previous revision's _early_exclusion function as baseline. Reuse the
    current function only when the implementations have been verified identical.
    source_rechecked describes the original second lookup, not a fresh download.
    """
    cases = _manifest(manifest)["cases"]
    rows = [r for r in cases if r["source"] == "arxiv"]
    require(rows and set(sources) == {r["event"] for r in cases})
    require(
        previous_records
        and previous_check == separation_check({"manifest": manifest, "records": previous_records})
    )
    aliases = {r["event"]: r["canonical_url"] for r in development_papers}
    require(len(aliases) == len(development_papers) == len(rows))
    require(set(aliases) == {r["event"] for r in rows})

    total = Counter(
        total=0,
        initial_only=0,
        previously_rechecked=0,
        before=0,
        after=0,
        changed=0,
        rechecked_before=0,
        rechecked_after=0,
    )
    # Start both provisional groups at zero before computing the overall totals.
    by_group = {r["group"]: total.copy() for r in rows}
    for row in rows:
        meta = sources[row["event"]]
        url = "https://arxiv.org/abs/" + row["ref"]
        require(meta["url"] == url and aliases[row["event"]] == url.removesuffix("v1"))
        require(meta["eligible_for_model"] is False)
        rechecked = flag(meta["source_rechecked"])
        before = _paper_scope(row, baseline)
        after = _paper_scope(row, _early_exclusion)
        for counts in (total, by_group[row["group"]]):
            counts["total"] += 1
            counts["previously_rechecked" if rechecked else "initial_only"] += 1
            counts["before"] += before
            counts["after"] += after
            counts["changed"] += before != after
            counts["rechecked_before"] += rechecked and before
            counts["rechecked_after"] += rechecked and after
    return dict(
        inventory=len(cases),
        prior_records_checked=previous_check["checked"],
        subject_filter_only=dict(total),
        by_group={k: dict(v) for k, v in by_group.items()},
        rss_eligible=None,
    )
