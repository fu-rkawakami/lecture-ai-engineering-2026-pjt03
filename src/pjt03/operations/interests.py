"""Current reader choices only. The dashboard reads counts, never reader tokens."""

from collections import Counter

from pjt03.adapters.dynamo import Conflict
from pjt03.common.config import Hold, digest, encoded
from pjt03.operations import trial
from pjt03.operations.owner_window import window
from pjt03.operations.runtime import deadline
from pjt03.reader.contract import ApiError
from pjt03.reader.daily import entry_version as public_version


def _key(desk, key, version):
    return "INTEREST#" + digest(encoded([desk.permit.grant, key, version]))


def _expiry(desk, binding, news):
    store = desk.store
    if store.settings.purpose == "daily":
        limit = min(binding["until"], deadline()) // 1000
        limit = min(limit, news.get("expires_at", limit))
    else:
        # Manual editions use a simulated publication clock but real session TTL.
        limit = int(store.session_until.timestamp())
    if store.settings.purpose == "daily" or window(store):
        limit = min(limit, desk.permit.until // 1000)
        if "release" in news:
            limit = min(limit, news["release"]["rights"]["until"] // 1000)
    return min(limit, news.get("retention_until", limit))


def state(desk, clock, subject, key, entry_version, interested=None):
    from pjt03.operations.shared_run import Scoped

    store = desk.store
    daily = store.settings.purpose == "daily"
    if not daily and not isinstance(store, Scoped):
        raise ApiError(403, "FORBIDDEN")
    article = _key(desk, key, entry_version)
    # Spread active tokens across buckets. OFF removes the token even where
    # DeleteItem is unavailable. No stable reader identifier spans editions.
    token = digest(encoded([store.partition("OP"), subject, article]))
    bucket = article + "#" + token[:3]
    for _ in range(4):
        members = store.get("OP", bucket) or dict(pk="OP", sk=bucket)
        if interested is not None:
            total = store.get("STATS", article) or dict(pk="STATS", sk=article)
        binding = store.get("SETUP", "READY")
        if daily and trial.enrolled(store, subject):
            raise ApiError(403, "FORBIDDEN")
        try:
            item, news = desk.publication(key, allow_published_view=False)
        except Hold as exc:
            if exc.reason == "UNAVAILABLE":
                raise ApiError(404, "UNAVAILABLE") from None
            raise
        if item.get("private_feature"):
            raise ApiError(404, "UNAVAILABLE")
        if public_version(item) != entry_version:
            raise ApiError(409, "CHECK_REQUIRED")
        now = int(clock.now().timestamp())
        expires = _expiry(desk, binding, news)
        if now >= expires:
            raise ApiError(403, "FORBIDDEN")
        active = set(members["tokens"]) if members.get("expires_at", 0) > now else set()
        current = token in active
        result = dict(entry_id=key, entry_version=entry_version, interested=current)
        if interested is None or current == interested:
            return result
        count = 0
        if total.get("expires_at", 0) > now:
            count = total["count"]
            expires = min(expires, total["expires_at"])
        if count < len(active):
            # A concurrent cancellation can land between the two reads.
            continue
        if interested:
            active.add(token)
            count += 1
        else:
            active.remove(token)
            count -= 1
        members.update(tokens=sorted(active), expires_at=expires)
        total.update(count=count, expires_at=expires)
        # Purging evidence can change the storage revision without changing
        # the public version. Pin the actual record that passed publication checks.
        guards = (("NEWS", key, news["revision"]),)
        if daily:
            guards += ((trial.CONFIG, trial._id(subject), None),)
        try:
            store.commit(
                members,
                total,
                active_grant=desk.permit.grant,
                setup_revision=binding["revision"],
                unchanged=guards,
            )
            return dict(result, interested=interested)
        except Conflict:
            continue
    raise Conflict


def summary(desk, listing, stats, now):
    counts = {
        row["sk"]: row["count"]
        for row in stats
        if row["sk"].startswith("INTEREST#")
        and row.get("expires_at", 0) > now.timestamp()
        and row.get("count", 0) > 0
    }
    articles, lectures = [], Counter()
    extended = window(desk.store) is not None
    for item in listing:
        key, version = item["id"], public_version(item)
        count = counts.get(_key(desk, key, version))
        if (
            not count
            or item.get("private_feature")
            or (extended and desk.is_published_view_only(key))
        ):
            continue
        articles.append(
            dict(
                entry_id=key,
                entry_version=version,
                title=item["title"],
                primary=item["primary"],
                count=count,
            )
        )
        lectures[item["primary"]] += count
    return dict(
        scope="daily" if desk.store.settings.purpose == "daily" else "manual",
        articles=articles,
        lectures=[dict(primary=p, count=n) for p, n in sorted(lectures.items())],
    )
