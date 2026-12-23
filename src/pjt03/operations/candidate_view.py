"""Read-only presentation for source review. Never follow links or grant permissions."""

from collections import Counter

from pjt03.common.config import digest, encoded
from pjt03.daily.early import discovery_start
from pjt03.discovery.board import token
from pjt03.discovery.matching import eligible
from pjt03.discovery.pipeline import reference
from pjt03.discovery.publisher_links import direct_links, official_hit
from pjt03.discovery.publishers import (
    known_hub_hint,
    other_providers_model,
    recognized_issuer,
    reference_page,
    review_issuer,
)
from pjt03.discovery.suggestions import cited, linkable, prioritize

from .feed_rules import _scopes


def cited_web_issuer(item):
    """Use only validated web citations. Do not grant source or model permissions."""
    if item.get("cited") is not True or item.get("routes") != ["web_search"]:
        return ""
    url = item.get("url")
    issuer = review_issuer(url)
    if not issuer or url.startswith("https://huggingface.co/") or other_providers_model(item):
        return ""
    return issuer


def mark_candidates(items, batch, desk, *, day):
    """Keep search citations and independently identified publisher links separate."""
    ids = {item["id"] for item in items if not item["verified"]}
    # Match only this edition's visible, still unverified links, never an older
    # snapshot, a future release or an unrelated model with a similar name.
    metadata = {}
    candidates = []
    start = discovery_start(day).isoformat()
    for result in batch.results:
        if result.status != "DONE" or result.route not in ("web_search", "hf_hub", "durability"):
            continue
        for hit in result.items:
            if hit.route == "durability" and not start <= (hit.day or "") <= day.isoformat():
                continue
            ref = reference(hit)
            key = token(ref)
            if key in ids:
                metadata[key] = hit, ref[1] in result.initial
            candidates.append(hit)
    visible = [
        hit
        for item in items
        if item["id"] in metadata
        and not item["verified"]
        and item["reason"] == "EVIDENCE_REQUIRED"
        and (hit := metadata[item["id"]][0]).url == item.get("url")
        and hit.title == item.get("title")
        and item["routes"] == [hit.route]
    ]
    direct = direct_links(candidates, visible=set(visible))
    for item in items:
        if item["id"] not in metadata or item["verified"]:
            continue
        hit, new = metadata[item["id"]]
        if item.get("url") != hit.url or item.get("title") != hit.title:
            continue
        if hit.route == "durability":
            if issuer := official_hit(hit):
                item["publisher_hint"] = issuer
            continue
        if new:
            # A different discovery route can find a previously decided release.
            eid = digest(encoded(("source", item["url"])))
            if eid not in desk.permit.excluded and not desk.store.get("NEWS", eid):
                item["first_seen"] = True
        if cited(hit):
            item["cited"] = True
            if issuer := cited_web_issuer(item):
                item["publisher_hint"] = issuer
        if hit.route == "hf_hub" and hit.url in direct and item["reason"] == "EVIDENCE_REQUIRED":
            item["publisher_reference"], item["publisher_source"] = direct[hit.url]
            item["publisher_hint"] = recognized_issuer(hit.url)


def restore_publisher_flags(report, board, binding, permit, store, day, now):
    """Older boards lack first_seen. Reconstruct hints without modifying the board."""
    from pjt03.common.clock import millis
    from pjt03.discovery.publishers import RESEARCH_POSTS
    from pjt03.discovery.runs import REQUESTS

    if any("first_seen" in i for i in report["items"]):
        return
    report["items"] = [dict(i) for i in report["items"]]
    pk = f"DISCOVERY#{day}#hf_hub"
    for item in report["items"]:
        if not item["reviewable"] or item["routes"] != ["hf_hub"]:
            continue
        official = next(
            (url for url, post in RESEARCH_POSTS.items() if post.identifies(item)), None
        )
        ref = board["refs"].get(item["id"])
        if not official or not ref or ref[0] != "hf_hub" or token(tuple(ref)) != item["id"]:
            continue
        hit = store.get(pk, ref[1])
        if (
            hit.get("change") == "NEW"
            and hit.get("grant") == permit.grant
            and hit.get("policy") == binding["discovery"]["hf_hub"]
            and millis(now) < min(hit.get("until", 0), hit.get("expires_at", 0) * 1000)
            and any(
                slot in REQUESTS["hf_hub"]
                and RESEARCH_POSTS[official].identifies(data)
                and store.get(pk, "RUN#" + slot).get("status") == "DONE"
                for slot, data in hit.get("requests", {}).items()
            )
            and not any(
                eid in permit.excluded or store.get("NEWS", eid)
                for eid in (digest(encoded(("source", u))) for u in (official, item["url"]))
            )
        ):
            item["first_seen"] = True


def present(report, board, binding, day):
    from pjt03.discovery.cloud_notes import PAGE

    from .cloud_updates import scope

    items = []
    excluded = set()
    managed = scope(binding, day)
    hidden = 0
    rules = [rule for _, rule in _scopes(binding, board, day)]
    for original in report["items"]:
        item = dict(original)
        if (
            "web_search" in item["routes"]
            and not item["verified"]
            and (item.get("cited") is not True or not linkable(item.get("url")))
        ):
            hidden += 1
            continue
        if (
            not item.pop("first_seen", False)
            or any(eligible(rule, item) for rule in rules)
            or (managed and item["url"] == PAGE)
        ):
            excluded.add(item["id"])
        if (
            item["routes"] == ["hf_hub"]
            and not item["verified"]
            and item["reason"] == "EVIDENCE_REQUIRED"
            and known_hub_hint(item)
            and not other_providers_model(item)
        ):
            item["hub_publisher"] = recognized_issuer(item["url"])
        if page := reference_page(item):
            item["publisher_reference"] = page
        items.append(item)
    report["items"] = (
        prioritize(items, excluded) if report["can_draft"] and report["can_register"] else items
    )
    report["hidden_search"] = hidden


def _stop(item):
    reason = item["reason"]
    if reason == "OUTSIDE_WINDOW":
        return "鮮度切れ"
    if (
        reason == "EVIDENCE_REQUIRED"
        and item.get("publisher_hint")
        and item["routes"] != ["hf_hub"]
    ):
        return "公式リンク候補・資料の確認待ち"
    if reason == "EVIDENCE_REQUIRED" and item.get("routes") == ["durability"]:
        return "公式発表のリンク未特定"
    if reason == "EVIDENCE_REQUIRED" and item.get("routes") == ["hf_hub"]:
        if item.get("first_seen") is not True:
            return "Hub・既出または初検出の対象外"
        if item.get("publisher_hint"):
            return "Hub・公式発表との対応を確認"
        # Ranking hint from the 18 registered orgs only; not proof of permission or official status.
        if isinstance(item.get("title"), str) and known_hub_hint(item):
            return "Hub・登録企業の新着を確認"
        return "Hub・その他の新着を確認"
    if reason in {"PERMISSION_DENIED", "PERMISSION_CHANGED", "EVIDENCE_REQUIRED"}:
        return "利用許可・資料の確認待ち"
    if reason == "REVIEW_OVERLAP":
        return "同日・同名の発表を確認"
    if reason == "AUTO_LIMIT":
        return "自動照合の取得先上限"
    if reason == "AUTO_AMBIGUOUS":
        return "複数の許可に一致"
    if reason in {"AUTO_UNMATCHED", "INVALID_PRIMARY", "EVIDENCE_CHANGED"}:
        return "資料と一致せず"
    if reason in {"AUTO_DUPLICATE", "PURPOSE_DENIED"}:
        return "既出・対象外"
    return "出典未確定"


def progress(board, rows, arrived, received, fresh):
    """Snapshot the initial selection. Do not include titles, urls or event identifiers."""
    view = board["view"]
    day = view["day"]
    # Unresolved hints are separate until the operator or an approved rule joins them.
    unresolved = [i for i in view["items"] if not i["verified"]]
    reasons = Counter(_stop(i) for i in unresolved)
    known = {i["id"] for i in view["items"] if i["verified"]}
    outcomes = {r["event_id"]: r for r in rows}
    # Previously enqueued events can be absent from a resumed selection.
    # A verification-only source passed its age check, but cannot be sent to the model.
    evidence = set(outcomes) | arrived
    checked = fresh | known | evidence
    merged = received | checked
    if stale := len(merged - checked):
        reasons["鮮度切れ"] += stale
    if excluded := len(checked - evidence):
        reasons["原稿作成の許可・対象外"] += excluded
    for key in evidence - arrived:
        row = outcomes.get(key, {})
        if row.get("check_origin") in ("judge", "validation"):
            reasons["照合不通過"] += 1
        elif row.get("status") == "EXCLUDED":
            reasons["選定対象外"] += 1
        elif row.get("reason") == "DRAFT_LIMIT":
            reasons["作成枠の上限"] += 1
        elif row.get("reason") == "SELECT_OUTPUT_LIMIT":
            reasons["選定の出力上限"] += 1
        elif row.get("reason") == "INPUT_TOO_LARGE" and not row.get("selection"):
            reasons["選定の入力上限"] += 1
        elif row.get("reason") == "ARTICLE_OUTPUT_LIMIT":
            reasons["原稿生成の出力上限"] += 1
        elif row.get("reason") == "CHECK_OUTPUT_LIMIT":
            reasons["照合の出力上限"] += 1
        elif row:
            reasons["原稿作成保留"] += 1
        else:
            reasons["選定に進まず"] += 1
    # A truncated projection cannot tell whether omitted hints are verified.
    complete = len(view["items"]) == view["total"]
    if not complete:
        reasons["一覧上限で内訳未確定"] += max(0, view["total"] - len(view["items"]))
    # Some products have no reliable time until an official source is resolved.
    # No time is inferred from search rank, Hub creation date or date of discovery.
    return dict(
        day=day,
        merged=len(merged) + len(unresolved) if complete else None,
        fresh=len(checked) if complete else None,
        evidence=len(evidence),
        drafted=len(arrived),
        reasons=dict(reasons),
    )
