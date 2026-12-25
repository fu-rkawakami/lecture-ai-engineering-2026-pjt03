"""Map drafted events to canonical source IDs without guessing legacy origins."""

from collections import Counter

from .source_outcomes import feed_id, valid_ids

_LANGS = frozenset({"ja", "en"})
_DIRECT = frozenset({"cloud_notes", "durability", "hf_hub"})
_FEEDS = frozenset({"official_rss", "report_rss"})
_BULLETINS = frozenset({"gcp", "workers", "gateway", "kubernetes"})


def _langs(values):
    if not isinstance(values, list | tuple) or any(
        not isinstance(v, str) or v not in _LANGS for v in values
    ):
        return None
    return [f"web_search.{v}" for v in values]


def _search_enabled(board):
    view = board.get("view")
    routes = view.get("routes") if isinstance(view, dict) else None
    if not isinstance(routes, list):
        return None
    return any(
        isinstance(r, dict) and r.get("id") == "web_search" and r.get("status") != "DISABLED"
        for r in routes
    )


def _web_search(board, event_id):
    refs = board.get("search_refs")
    reqs = board.get("requests", ())
    drafts = board.get("record_drafts", {})
    if (
        not isinstance(refs, dict)
        or not isinstance(reqs, list | tuple)
        or not isinstance(drafts, dict)
    ):
        return None
    hits = [
        r
        for r in (*reqs, *drafts.values())
        if isinstance(r, dict)
        and isinstance(r.get("rights"), dict)
        and r["rights"].get("event") == event_id
    ]
    if len(hits) != 1 or not isinstance(ids := hits[0].get("ids"), list | tuple) or not ids:
        return None
    found = set()
    for token in ids:
        if not isinstance(token, str):
            return None
        if token in refs:
            items = _langs(refs[token])
            if items is None:
                return None
            found.update(items)
    return found or None


def lookup(board, event_id, rights, *, rules=None):
    if not isinstance(board, dict) or not isinstance(event_id, str) or not event_id:
        return None
    if rights is None:
        snap = board.get("paper_search")
        if snap is None:
            if _search_enabled(board) is not False:
                return None
            extra = []
        elif not isinstance(snap, dict):
            return None
        elif (extra := _langs(snap.get(event_id, []))) is None:
            return None
        result = sorted({"arxiv", *extra})
        return result if valid_ids(result) else None
    if (
        not isinstance(rights, dict)
        or "replay_id" in rights
        or rights.get("event", event_id) != event_id
    ):
        return None
    bulletin = rights.get("bulletin")
    if "bulletin" in rights and (not isinstance(bulletin, str) or bulletin not in _BULLETINS):
        return None
    routes = ["bulletin"] if bulletin and "routes" not in rights else rights.get("routes")
    if not isinstance(routes, list | tuple) or not routes:
        return None
    if bulletin and "bulletin" not in routes:
        return None
    found = set()
    for route in routes:
        if not isinstance(route, str):
            return None
        if route == "bulletin" and bulletin:
            found.add(f"bulletin.{bulletin}")
        elif route in _DIRECT:
            found.add(route)
        elif route in _FEEDS:
            key = rights.get("rule_id")
            if not isinstance(key, str) or not key:
                return None
            endpoint = (rules or {}).get(key, {}).get("feed")
            if not isinstance(endpoint, str) or not endpoint:
                return None
            found.add(feed_id(route, endpoint))
        elif route == "web_search":
            if (items := _web_search(board, event_id)) is None:
                return None
            found.update(items)
        else:
            return None
    return valid_ids(sorted(found))


def reached(arrivals):
    if not isinstance(arrivals, dict):
        return None
    counts = Counter()
    for ids in arrivals.values():
        if not isinstance(ids, list) or not all(isinstance(s, str) for s in ids):
            return None
        unique = valid_ids(sorted(set(ids)))
        if unique is None:
            return None
        counts.update(unique)
    return dict(counts)
