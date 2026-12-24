"""Freeze one owner-requested collection. No model calls, publication or date changes."""

from collections import Counter
from datetime import date, datetime, timedelta

from pjt03.common.config import digest, encoded
from pjt03.daily.desk import minute
from pjt03.reader.contract import ApiError

ARCHIVE = {
    "arxiv": "arXiv cs.IR",
    "durability": "The Durability Curve",
    "hf_hub": "Hugging Face Hub",
    "web_search": "OpenAI Web Search",
}
BULLETINS = {
    "cloud": "Google Cloud（Gemini・Claude）",
    "gcp": "Google Cloud 総合",
    "workers": "Cloudflare Workers AI",
    "gateway": "Cloudflare AI Gateway",
    "kubernetes": "Kubernetes",
}


def _key(run, day):
    return f"RUN#{run.marker['run_id']}#COLLECTION#{day}"


def _require(ok):
    if not ok:
        raise ApiError(409, "UNAVAILABLE")


def _batch(day, name, entries):
    cutoff = minute(day, 18, 3)
    start = minute(day + timedelta(days=1), 7) - timedelta(days=7)
    kept = {}
    excluded = dict(outside=0, undated=0, duplicate=0)
    for item in entries:
        ref = item["ref"]
        _require(type(ref) is str and 0 < len(ref) <= 256)
        if name in ARCHIVE:
            _require(set(item) == {"ref", "day"})
            if name == "durability":
                if not item["day"]:
                    excluded["undated"] += 1
                    continue
                if not start.date().isoformat() <= item["day"] <= str(day):
                    excluded["outside"] += 1
                    continue
        else:
            _require(set(item) == {"ref", "day", "when", "title", "url", "version"})
            published = datetime.fromisoformat(item["when"])
            _require(published.tzinfo and item["day"] == str(published.date()))
            if not start <= published <= cutoff:
                excluded["outside"] += 1
                continue
        _require(ref not in kept or kept[ref] == item)
        if ref in kept:
            excluded["duplicate"] += 1
        kept[ref] = item
    return {"count": len(entries), "items": list(kept.values()), "excluded": excluded}


def freeze(run, day: date, groups, *, setup_revision, expires_at):
    """One conditional write with the marker. Archived inputs are versioned pointers only."""
    run.check()
    _require(not run.marker.get("shared_daily"))
    _require(day == run.day and set(groups) == set(ARCHIVE) | set(BULLETINS))
    days = run.marker.get("collected_days", [])
    _require(str(day) not in days)
    _require(run.clock.now().timestamp() < expires_at <= run.marker["expires_at"])
    snapshot = dict(
        pk="OWNER_PRODUCTS",
        sk=_key(run, day),
        day=str(day),
        grant=run.permit.grant,
        expires_at=expires_at,
        groups={name: _batch(day, name, entries) for name, entries in groups.items()},
    )
    _require(len(encoded(snapshot)) <= 245000)
    run.base.commit(
        dict(run.marker, collected_days=[*days, str(day)]),
        snapshot,
        active_grant=run.permit.grant,
        setup_revision=setup_revision,
    )


def _legacy_counts(run, row):
    # Older snapshots are bound to AI input records by digest. Never rewrite them.
    if all("excluded" in group for group in row["groups"].values()):
        return {}
    extra = run.base.get("OWNER_PRODUCTS", row["sk"] + "#EXCLUSIONS")
    if (
        extra
        and extra["grant"] == row["grant"]
        and run.clock.now().timestamp() < extra["expires_at"] <= row["expires_at"]
        and extra["snapshot"] == digest(encoded(row))
    ):
        return extra["counts"]
    return {}


def _breakdown(group, counts):
    if (
        isinstance(counts, dict)
        and set(counts) == {"outside", "undated", "duplicate"}
        and all(type(n) is int and n >= 0 for n in counts.values())
        and sum(counts.values()) == group["count"] - len(group["items"])
    ):
        return counts
    return None


def _supplement(run, row, summary):
    # Extra links are discovery only. The AI plan and its checksum stay frozen.
    extra = run.base.get("OWNER_PRODUCTS", row["sk"] + "#SEARCH")
    if not extra or not (
        extra["day"] == row["day"]
        and extra["grant"] == row["grant"]
        and run.clock.now().timestamp() < extra["expires_at"] <= row["expires_at"]
        and extra["snapshot"] == digest(encoded(row))
    ):
        return
    reasons = Counter(extra["excluded"].values())
    size = reasons.total()
    for f in summary["feeds"]:
        if f["name"] == ARCHIVE["web_search"]:
            f["name"] += "（初回）"
    summary["feeds"].append(
        dict(
            name="OpenAI Web Search（追加検索）",
            count=size,
            kept=size,
            archive=True,
            excluded=dict(outside=0, undated=0, duplicate=0),
        )
    )
    if "review" in summary:
        labels = {
            "not_release": "追加検索・個別発表以外",
            "restricted": "追加検索・利用条件または再送制限",
            "unverified": "追加検索・原稿に使える根拠が未確認",
        }
        added = [dict(label=labels[k], count=n) for k, n in reasons.most_common()]
        review = summary["review"]
        summary["review"] = dict(review, reasons=[*review["reasons"], *added])


def reports(run):
    result = []
    for day in reversed(run.marker.get("collected_days", [])):
        _require(day <= str(run.day))
        row = run.base.get("OWNER_PRODUCTS", _key(run, day))
        if not row or row["expires_at"] <= run.clock.now().timestamp():
            continue
        _require(row["grant"] == run.permit.grant and row["day"] == day)
        _require(row["expires_at"] <= run.marker["expires_at"])
        legacy = _legacy_counts(run, row)
        feeds = []
        for key, name in (ARCHIVE | BULLETINS).items():
            group = row["groups"][key]
            feeds.append(
                dict(
                    name=name,
                    count=group["count"],
                    kept=len(group["items"]),
                    archive=key in ARCHIVE,
                    excluded=_breakdown(group, group.get("excluded", legacy.get(key))),
                )
            )
        summary = dict(day=day, feeds=feeds)
        pending = row.get("search_run", {}).get("incomplete", [])
        if pending:
            summary["search_incomplete"] = [lang for lang in ("ja", "en") if lang in pending]
        review = run.marker.get("reviews", {}).get(day)
        if review:
            summary["review"] = review["stats"]
            if "issued" in review:
                summary["published"] = len(review["issued"])
        if pending:
            _supplement(run, row, summary)
        result.append(summary)
    return result
