"""Owner-authorized RSS and single page scopes. Discovery URLs never become fetch targets."""

import re
from collections import Counter
from copy import deepcopy
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit

from pjt03.administration.policy import public_url
from pjt03.common.clock import JST, closed, earliest, millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.daily.desk import minute
from pjt03.daily.read_model import is_hex64, is_source_stopped
from pjt03.discovery.hub_card import validate_scope
from pjt03.discovery.matching import inside
from pjt03.discovery.primary import protected_domain
from pjt03.discovery.publishers import RESEARCH_POSTS, publication_key
from pjt03.discovery.types import clean_url
from pjt03.editorial.selection import exact
from pjt03.operations import runtime

from . import direct_feed, media_feed
from .release_identity import covered
from .source_kind import extra_fields, validate_source

MAX_RULES = 18
MAX_AUTO_FETCHES = 5

FIELDS = "feed prefix issuer product hub_org interval basis draft_basis until"


def _fields(data):
    # Keep existing grants and their fingerprints intact.
    return (
        FIELDS
        + extra_fields(data)
        + "".join(
            " " + k
            for k in (
                "page",
                "unversioned",
                "report_headlines",
                "discover_from_feed",
                "outlet_reviewed",
                "additional_products",
            )
            if k in data
        )
    )


def _expires(until):
    return millis(minute(date.fromisoformat(until) + timedelta(days=1), 0))


def _limit(binding):
    return earliest(binding["until"], binding["discovery_plan"]["until"])


def view(binding):
    limit = _limit(binding)
    end = limit and datetime.fromtimestamp(limit / 1000, JST).date() - timedelta(days=1)
    return dict(
        **({"rules_until": end.isoformat()} if end else {}),
        rules=[
            dict(id=key, **{k: rule[k] for k in _fields(rule).split()})
            for key, rule in binding.get("feed_rules", {}).items()
        ],
    )


def _validate(data, now, limit):
    exact(data, "action confirmed " + _fields(data))
    validate_source(data)
    try:
        for key in ("feed", "prefix", "basis", "draft_basis"):
            url = data[key]
            if (
                public_url(url) != url
                or len(url) > 1024
                or clean_url(url) != url
                or protected_domain(url)
            ):
                raise ValueError
        prefix = urlsplit(data["prefix"])
        issuer = data["issuer"]
        report_rss = (
            data.get("report_headlines") is True
            and data.get("source_kind") == "report"
            and not data.get("page")
            and not data.get("unversioned")
            and not data["hub_org"]
        )
        if "outlet_reviewed" in data or "additional_products" in data:
            media_feed.validate(data)
        post = RESEARCH_POSTS.get(data["feed"])
        hub_card = prefix.netloc == "huggingface.co" and data.get("source_kind") == "model_card"
        if hub_card:
            validate_scope(data)
        if (
            data["confirmed"] is not True
            or ("report_headlines" in data and not report_rss)
            or type(data["interval"]) is not int
            or not 1 <= data["interval"] <= 86400
            or prefix.netloc != urlsplit(data["feed"]).netloc
            or prefix.query
            or not re.fullmatch(r"/(?:[A-Za-z0-9_-]+/)+", prefix.path)
            or any(type(data.get(k, False)) is not bool for k in ("page", "unversioned"))
            or (data.get("page") and not hub_card and not inside(data, data["feed"]))
            or (post and not post.scoped(data))
            or (
                not post
                and not report_rss
                and not data.get("unversioned")
                and " " in data["product"]
            )
            or len(data["product"]) > 60
            or not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9-]*(?: [A-Za-z0-9][A-Za-z0-9-]*)*", data["product"]
            )
            or (
                data["hub_org"]
                and (data.get("page") or data.get("unversioned") or " " in data["product"])
            )
            or not re.fullmatch("(?:[A-Za-z0-9][A-Za-z0-9_-]{0,63})?", data["hub_org"])
            or type(issuer) is not str
            or not issuer.isprintable()
            or not issuer.strip()
            or len(issuer) > 120
            or date.fromisoformat(data["until"]).isoformat() != data["until"]
            or closed(now, _expires(data["until"]))
            or earliest(limit, _expires(data["until"])) != _expires(data["until"])
        ):
            raise ValueError
        return hub_card
    except TypeError, ValueError, OverflowError:
        raise Hold("INVALID_PERMISSION") from None


def _key(rule):
    return digest(encoded(["feed-rule-v1", rule]))


def manage(store, clock, data):
    from .discovery import _plan
    from .manual import Run
    from .owner_window import Window
    from .shared_run import Scoped, sync_manual_setup

    if isinstance(store, Window):
        raise Hold("PURPOSE_DENIED")
    now = clock.now().astimezone(JST)
    if not isinstance(data, dict):
        raise Hold("INVALID_PERMISSION")
    if isinstance(store, (Run, Scoped)):
        run = store if isinstance(store, Run) else store.run
        action = data.get("action")
        if action == "remove":
            exact(data, "action id")
            rule_id = data["id"]
            if not is_hex64(rule_id):
                raise Hold("PERMISSION_CHANGED")

            def _remove(binding):
                target_rules = binding.get("feed_rules")
                if not isinstance(target_rules, dict) or rule_id not in target_rules:
                    raise Hold("PERMISSION_CHANGED")
                del target_rules[rule_id]
                return rule_id

            return sync_manual_setup(run, _remove, stopped=True, stop_digest=rule_id)
        if action != "add":
            raise Hold("INVALID_PERMISSION")
        owner_setup = run.check(stopped=False)
        plan = _plan(run.base, owner_setup, now)
        if not plan:
            raise Hold("PERMISSION_DENIED")
        rules = owner_setup.get("feed_rules", {})
        hub_card = _validate(data, now, _limit(owner_setup))
        if "discover_from_feed" in data and (
            owner_setup.get("purpose") != "early"
            or not direct_feed.eligible(data)
            or (
                not media_feed.opted_in(data)
                and any(
                    r.get("discover_from_feed") and not media_feed.opted_in(r)
                    for r in rules.values()
                )
            )
        ):
            raise Hold("INVALID_PERMISSION")
        if any(
            x["rule"]["feed"] == data["feed"]
            for x in owner_setup.get("bulletin_grants", {}).values()
        ):
            raise Hold("INVALID_PERMISSION")
        if len(rules) >= MAX_RULES or any(r["feed"] == data["feed"] for r in rules.values()):
            raise Hold("INVALID_PERMISSION")
        rule = dict(
            **{k: data[k] for k in _fields(data).split()},
            reviewed=now.date().isoformat(),
            registered_at=millis(now),
            grant=run.permit.grant,
            plan=digest(encoded(plan)),
            revision=owner_setup["revision"],
        )
        if hub_card:
            rule["hub_card"] = True  # New opt-in only. Never widen an existing grant.
        rule_key = _key(rule)
        run.permit.check(clock.now())

        def _add(binding):
            target_rules = binding.setdefault("feed_rules", {})
            if (
                rule_key in target_rules
                or len(target_rules) >= MAX_RULES
                or any(r["feed"] == data["feed"] for r in target_rules.values())
            ):
                raise Hold("INVALID_PERMISSION")
            target_rules[rule_key] = deepcopy(rule)
            return rule_key

        return sync_manual_setup(run, _add, stopped=False, check_digest=rule_key)
    binding = store.get("SETUP", "READY")
    plan = _plan(store, binding, now)
    if not plan:
        raise Hold("PERMISSION_DENIED")
    permit = runtime.active(store, now)
    rules = binding.setdefault("feed_rules", {})
    if data.get("action") == "add":
        hub_card = _validate(data, now, _limit(binding))
        if "discover_from_feed" in data and (
            binding.get("purpose") != "early"
            or not direct_feed.eligible(data)
            or (
                not media_feed.opted_in(data)
                and any(
                    r.get("discover_from_feed") and not media_feed.opted_in(r)
                    for r in rules.values()
                )
            )
        ):
            raise Hold("INVALID_PERMISSION")
        if any(
            x["rule"]["feed"] == data["feed"] for x in binding.get("bulletin_grants", {}).values()
        ):
            raise Hold("INVALID_PERMISSION")
        if len(rules) >= MAX_RULES or any(r["feed"] == data["feed"] for r in rules.values()):
            raise Hold("INVALID_PERMISSION")
        rule = dict(
            **{k: data[k] for k in _fields(data).split()},
            reviewed=now.date().isoformat(),
            registered_at=millis(now),
            grant=permit.grant,
            plan=digest(encoded(plan)),
            revision=binding["revision"],
        )
        if hub_card:
            rule["hub_card"] = True  # New opt-in only. Never widen an existing grant.
        rules[_key(rule)] = rule
    elif data.get("action") == "remove":
        exact(data, "action id")
        if type(data["id"]) is not str or data["id"] not in rules:
            raise Hold("PERMISSION_CHANGED")
        del rules[data["id"]]
    else:
        raise Hold("INVALID_PERMISSION")
    permit.check(clock.now())
    if len(encoded(binding)) > 340000:
        raise Hold("INVALID_PERMISSION")
    store.commit(binding)


def active(binding, key, now):
    rule = binding.get("feed_rules", {}).get(key)
    return bool(
        rule
        and key == _key(rule)
        and rule["grant"] == binding["grant"]
        and rule["plan"] == digest(encoded(binding.get("discovery_plan")))
        and not closed(now, _limit(binding), _expires(rule["until"]))
        and "paused" not in binding
        and "revoked" not in binding
    )


def _scopes(binding, board, day):
    from pjt03.discovery.cloud_notes import FEED

    from .discovery import _deadline

    cutoff = millis(_deadline(day, binding["purpose"]))
    for key, rule in binding.get("feed_rules", {}).items():
        if rule["feed"] == FEED:
            continue  # Parsed only by cloud_updates to isolate licensed paragraphs.
        if rule["registered_at"] >= cutoff or not active(binding, key, minute(day, 7, 15)):
            continue
        if any((r["feed"] or r["official"]) == rule["feed"] for r in board["requests"]):
            continue
        yield key, rule


def discovery_scopes(binding, day):
    """Include opted-in feeds even if a request for the same publisher now exists."""
    for key, rule in _scopes(binding, {"requests": []}, day):
        if direct_feed.eligible(rule):
            yield key, rule


def _offers(scopes, items):
    from pjt03.discovery.matching import eligible

    for key, rule in scopes:
        candidates = [
            item for item in items if item["reason"] != "REVIEW_OVERLAP" and eligible(rule, item)
        ]
        if candidates:
            yield key, rule, candidates


def _read(journal, binding, key, rule):
    feed = rule["feed"]

    def check():
        current = journal.runs.check()
        if (
            current["revision"] != binding["revision"]
            or not active(current, key, journal.runs.clock.now())
            or is_source_stopped(journal.runs.store, key)
        ):
            raise Hold("PERMISSION_CHANGED")

    check()
    if not journal.reserve_endpoint(feed, rule["interval"], setup_revision=binding["revision"]):
        raise Hold("INTERVAL")
    check()
    kind = "hub_card" if rule.get("hub_card") else "page" if rule.get("page") else "rss"
    return journal.fetch_endpoint(feed, (feed,), kind=kind)


def _include(board, req, by_id, refs):
    """Keep the operator's own requests and promote new matches into the bounded view."""
    items = board["view"]["items"]
    added = [by_id[i] for i in req["ids"] if i not in board["refs"]]
    visible = added + items
    kept = dict(board["refs"])
    for item in added:
        kept[item["id"]] = refs[item["id"]]
    requests = [*board["requests"], req]
    protected = {i for r in requests for i in r["ids"]}
    updated = dict(board, view=dict(board["view"], items=visible), refs=kept, requests=requests)
    for item in reversed(items):
        if len(visible) <= 100 and len(encoded(updated)) <= 325000:
            break
        if item["verified"] or item["id"] in protected:
            continue
        visible.remove(item)
        kept.pop(item["id"], None)
    if len(visible) > 100 or len(encoded(updated)) > 325000:
        return False
    board.update(updated)
    return True


def apply_rules(desk, journal, board, binding, day, cache, *, prior):
    """At cutoff only. Claim once before GET. Persist approvals and board atomically."""
    from pjt03.discovery.matching import _releases, matches

    from .discovery import _approval, _validate, overflow
    from .releases import grant_draft

    if board.get("auto_started") or board.get("ranked") or board.get("refresh_papers"):
        return
    # Skip already covered URLs before reserving a GET. Persist this outcome
    # even if there are no other matching feeds for the current batch.
    duplicates = [
        item
        for item in board["view"]["items"]
        if item.get("reviewable") and publication_key(item["url"]) in prior
    ]
    if duplicates:
        for item in duplicates:
            item.update(reason="AUTO_DUPLICATE", reviewable=False)
        desk.store.commit(board, active_grant=desk.permit.grant, setup_revision=binding["revision"])
    if not binding.get("feed_rules"):
        return
    scopes = [
        (k, r) for k, r in _scopes(binding, board, day) if not is_source_stopped(desk.store, k)
    ]
    if not scopes:
        return
    direct = {
        k: r for k, r in scopes if direct_feed.eligible(r) and binding.get("purpose") == "early"
    }

    def attempt(key):
        if media_feed.opted_in(direct[key]):
            return board.setdefault("media_attempts", {}).setdefault(key, dict(rule=key))
        return board.setdefault("feed_attempt", dict(rule=key))

    def stop(state):
        if direct:
            board["auto_started"] = True
            for key in direct:
                attempt(key)["state"] = state
            desk.store.commit(
                board, active_grant=desk.permit.grant, setup_revision=binding["revision"]
            )

    if len(board["requests"]) >= 10:
        stop("AUTO_LIMIT")
        return
    try:
        hidden, refs = overflow(journal, board, day)
    except Hold, ValueError:
        stop("HISTORY_UNAVAILABLE")
        # Missing hits may conceal an ambiguous match. Keep manual work independent.
        return
    refs.update(board["refs"])
    items = board["view"]["items"] + [
        item for item in hidden if publication_key(item["url"]) not in prior
    ]
    offers = list(_offers(scopes, items))
    if not offers and not direct:
        return
    board["auto_started"] = True
    store = desk.store
    for key, rule in direct.items():
        attempt(key)["state"] = "STARTED"
        if not any(k == key for k, _, _ in offers):
            offers.append((key, rule, []))
    by_id = {i["id"]: i for i in items}
    for _, _, items in offers:
        for item in items:
            item["reason"] = "OUTCOME_UNKNOWN"
    store.commit(board, active_grant=desk.permit.grant, setup_revision=binding["revision"])
    plan = binding["discovery_plan"]
    overlap = Counter(i["id"] for _, _, group in offers for i in group)
    seen = set()
    # Count overlapping authorizations before applying the daily request limit.
    # A pinned Google Atom scope uses one slot outside this loop.
    from .bulletin_updates import scopes as bulletin_scopes
    from .cloud_updates import scope

    remaining = (
        MAX_AUTO_FETCHES - int(bool(scope(binding, day))) - len(bulletin_scopes(binding, day))
    )
    if len(offers) > remaining:
        offers.sort(key=lambda offer: offer[0])
        offset = day.toordinal() * remaining % len(offers)
        offers = offers[offset:] + offers[:offset]
    for key, rule, items in offers:
        discover = key in direct
        unique = [i for i in items if overlap[i["id"]] == 1]
        for item in items:
            item["reason"] = "AUTO_UNMATCHED" if overlap[item["id"]] == 1 else "AUTO_AMBIGUOUS"
        if not unique and not discover:
            continue
        if remaining == 0 or len(board["requests"]) >= 10:
            if discover:
                attempt(key)["state"] = "AUTO_LIMIT"
            for item in unique:
                item["reason"] = "AUTO_LIMIT"
            continue
        remaining -= 1
        try:
            body = _read(journal, binding, key, rule)
            records = None
            if discover and media_feed.opted_in(rule):
                records = media_feed.rows(rule, body, day, desk.now())
                found = list(media_feed.linked(rule, unique, records))
            else:
                found = matches(rule, unique, body, day, desk.now())
            new_ids = set()
            if discover:
                if records is None:
                    records = _releases(rule, body, day, desk.now())
                attempt(key)["obtained"] = len(records)
                for match, entry, ref in direct_feed.additions(
                    key, rule, body, day, desk.now(), by_id.values(), scopes, prior, records=records
                ):
                    if len(found) >= 10:
                        break
                    ident = entry["id"]
                    if ident not in by_id:
                        new_ids.add(ident)
                        by_id[ident] = entry
                        refs[ident] = ref
                        found.append(match)
                attempt(key).update(state="DONE", count=0)
        except (OSError, Hold, ValueError) as exc:
            if discover:
                attempt(key)["state"] = "OUTCOME_UNKNOWN" if isinstance(exc, OSError) else "FAILED"
            for item in unique:
                item["reason"] = exc.reason if isinstance(exc, Hold) else "AUTO_FAILED"
            continue
        for match in found:
            if len(board["requests"]) >= 10:
                break
            data = dict(
                issuer=match.get("issuer", rule["issuer"]),
                product=match.get("product", rule["product"]),
                **{k: v for k, v in match.items() if k not in ("issuer", "product")},
                **{k: rule[k] for k in extra_fields(rule).split()},
                **{k: rule[k] for k in ("interval", "basis", "draft_basis")},
                feed="" if rule.get("page") and not rule.get("hub_card") else rule["feed"],
                day=day.isoformat(),
                confirmed=True,
                draft=True,
            )
            try:
                _validate(data, day, refs)
            except Hold:
                continue
            req = dict(
                data,
                reviewed=rule["reviewed"],
                expires=board["expires_at"] * 1000,
                rule_id=key,
                status="PENDING",
            )
            if rule.get("hub_card"):
                req["hub_card"] = True
            approval = _approval(req, refs)
            if (
                approval.event_id in desk.permit.excluded
                or store.get("NEWS", approval.event_id)
                or covered(data, prior, board["requests"])
                or seen.intersection(data["ids"])
            ):
                for i in data["ids"]:
                    by_id[i]["reason"] = "AUTO_DUPLICATE"
                continue
            # Validate rights and the final request size before changing the board.
            staged = dict(binding, release_grants=dict(binding.get("release_grants", {})))
            try:
                grant_draft(staged, req, approval, plan, day, desk.permit)
            except Hold:
                for i in data["ids"]:
                    by_id[i]["reason"] = "AUTO_FAILED"
                continue
            if not _include(board, req, by_id, refs):
                continue
            if new_ids.intersection(data["ids"]):
                board["view"]["total"] += 1
                attempt(key)["count"] += 1
            binding["release_grants"] = staged["release_grants"]
            binding["primary_approvals"].append(approval.fingerprint)
            cache[journal.cache_key(approval)] = body
            seen.update(data["ids"])
            for i in data["ids"]:
                by_id[i].update(reason="AWAITING_VERIFICATION", reviewable=False, automatic=True)
    desk.permit.check(desk.now())
    if len(encoded(board)) > 330000 or len(encoded(binding)) > 340000:
        raise Hold("INVALID_PERMISSION")
    store.commit(binding, board)
