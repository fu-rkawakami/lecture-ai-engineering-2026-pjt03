"""Owner-only historical search. Never reuse the outcome of a scheduled search."""

from datetime import date, timedelta

from pjt03.common.config import digest, encoded
from pjt03.daily.desk import minute
from pjt03.discovery.runs import hit_key
from pjt03.discovery.search import QUERIES
from pjt03.discovery.types import Hit

from .manual_collection import _batch, _key, _require


def query(day: date, language: str, *, focused=False) -> str:
    """Anchor the usual 24-hour search to the scheduled time, including the timezone."""
    end = minute(day, 16)
    start = end - timedelta(days=1)
    window = f"[{start.isoformat()}, {end.isoformat()})"
    _require(language in QUERIES)
    if focused:
        if language == "ja":
            return f"{window} に公開された生成AIモデルまたはAI開発ツールの新機能を最大3件。発表企業の個別発表への引用と日付、名称だけを返す。期間外・日時不明は除外。検索は3回以内。"
        return f"Find up to 3 official AI model or developer tool releases announced in {window}. Cite the original release and give only its name and date. Skip undated and out-of-window items. Use at most 3 searches."
    if language == "ja":
        return (
            QUERIES[language].replace("過去24時間", window)
            + "期間外や発表日時不明の資料は除外してください。"
        )
    return (
        QUERIES[language].replace("the last 24 hours", window)
        + " Exclude undated or out-of-window announcements."
    )


def complete(run, day, *, results, snapshot, setup_revision, focused=False):
    """Finish an empty search slot once, before any editorial inputs or decisions."""
    run.check()
    marker = run.marker
    _require(day == run.day and str(day) in marker.get("collected_days", ()))
    _require(
        str(day) not in marker.get("reviews", {})
        and str(day) not in marker.get("review_attempts", {})
    )
    pk = f"REPLAY#MANUAL#{marker['run_id']}#{day}"
    _require(not next(iter(run.base.query(pk, "")), None))
    row = run.base.get("OWNER_PRODUCTS", _key(run, day))
    _require(row and row["day"] == str(day) and row["grant"] == run.permit.grant)
    _require(digest(encoded(row)) == snapshot)
    _require(run.clock.now().timestamp() < row["expires_at"] <= marker["expires_at"])
    _require(row["groups"]["web_search"]["count"] == 0 and "search_run" not in row)
    _require(set(results) == set(QUERIES))
    hits = {}
    incomplete = []
    for language, batch in results.items():
        _require(batch["query_hash"] == digest(query(day, language, focused=focused).encode()))
        if batch["status"] == "INCOMPLETE_MAX_OUTPUT_TOKENS":
            _require(not batch["hits"])
            incomplete.append(language)
            continue
        _require(batch["status"] == "DONE")
        for hit in batch["hits"]:
            _require(isinstance(hit, Hit) and hit.route == "web_search" and hit.url)
            hits.setdefault(hit.url, dict(ref=hit_key(hit), day=hit.day))
    row["groups"]["web_search"] = _batch(day, "web_search", hits.values())
    row["search_run"] = dict(
        previous=snapshot,
        incomplete=sorted(incomplete),
        queries={k: v["query_hash"] for k, v in results.items()},
    )
    _require(len(encoded(row)) <= 245000)
    run.check()
    run.base.commit(dict(marker), row, active_grant=run.permit.grant, setup_revision=setup_revision)


def supplement(run, day, *, results, snapshot, setup_revision, excluded):
    """Attach unverified links after selection starts, without changing the editorial batch."""
    run.check()
    _require(run.day == day and str(day) in run.marker.get("collected_days", ()))
    row = run.base.get("OWNER_PRODUCTS", _key(run, day))
    _require(row and row["day"] == str(day) and row["grant"] == run.permit.grant)
    _require(digest(encoded(row)) == snapshot)
    _require(run.clock.now().timestamp() < row["expires_at"] <= run.marker["expires_at"])
    _require(row["search_run"]["incomplete"] == sorted(QUERIES) and set(results) == set(QUERIES))
    _require(not row["groups"]["web_search"]["count"])
    links = {}
    for language, batch in results.items():
        _require(batch["status"] == "DONE")
        _require(batch["query_hash"] == digest(query(day, language, focused=True).encode()))
        for hit in batch["hits"]:
            _require(isinstance(hit, Hit) and hit.route == "web_search" and hit.url)
            links.setdefault(hit.url, hit_key(hit))
    _require(set(links.values()) == set(excluded))
    _require(
        all(reason in ("not_release", "unverified", "restricted") for reason in excluded.values())
    )
    extra = dict(
        pk=row["pk"],
        sk=row["sk"] + "#SEARCH",
        grant=row["grant"],
        day=str(day),
        snapshot=snapshot,
        expires_at=row["expires_at"],
        excluded=excluded,
    )
    _require(len(encoded(extra)) <= 200000)
    run.check()
    run.base.commit(extra, active_grant=run.permit.grant, setup_revision=setup_revision)
