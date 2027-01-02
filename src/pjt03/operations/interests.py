"""Current reader choices only. The dashboard reads counts, never reader tokens."""

from collections import Counter
from functools import partial

from pjt03.adapters.dynamo import Conflict, Store
from pjt03.common.config import Hold, digest, encoded
from pjt03.daily.read_model import read_guards
from pjt03.operations import trial
from pjt03.operations.releases import last_second
from pjt03.reader.contract import ApiError
from pjt03.reader.daily import entry_version as public_version


def _key(desk, key, version):
    return "INTEREST#" + digest(encoded([desk.permit.grant, key, version]))


def _still_open(clock, end):
    """The second it was checked. Refuse once the article has ended, which changes no row."""
    now = int(clock.now().timestamp())
    if now >= end:
        raise ApiError(404, "UNAVAILABLE")
    return now


def _still_counted(still_open, end):
    """A choice is never reported from a total that has ended while its article goes on."""
    if still_open() >= end:
        raise Conflict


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
        # A manual run hides ended rows. Its tokens may still be counted in the total.
        members = Store.get(store, "OP", bucket) or dict(pk="OP", sk=bucket)
        if interested is not None:
            total = store.get("STATS", article) or dict(pk="STATS", sk=article)
        binding = store.get("SETUP", "READY")
        if daily and trial.enrolled(store, subject):
            raise ApiError(403, "FORBIDDEN")
        try:
            item, news = desk.publication(key)
        except Hold as exc:
            if exc.reason == "UNAVAILABLE":
                raise ApiError(404, "UNAVAILABLE") from None
            raise
        if item.get("private_feature"):
            raise ApiError(404, "UNAVAILABLE")
        if public_version(item) != entry_version:
            raise ApiError(409, "CHECK_REQUIRED")
        expires = last_second(desk, binding, news)
        still_open = partial(_still_open, clock, expires)
        now, end = still_open(), members.get("expires_at", 0)
        active = set(members["tokens"]) if end > now else set()
        current = token in active
        result = dict(entry_id=key, entry_version=entry_version, interested=current)
        if interested is None or current == interested:
            return result
        count = 0
        if total.get("expires_at", 0) > now:
            count = total["count"]
            expires = min(expires, total["expires_at"])
            if end < expires and members.get("tokens"):
                # No write lets choices end before their total. Changing either could count one
                # reader twice, or drop another.
                continue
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
        guards = read_guards(store, key, news)
        if daily:
            guards += ((trial.CONFIG, trial._id(subject), None),)
        still_counted = partial(_still_counted, still_open, expires)
        try:
            store.commit(
                members,
                total,
                active_grant=desk.permit.grant,
                setup_revision=binding["revision"],
                unchanged=guards,
                before_send=still_counted,
            )
        except Conflict:
            still_open()
            continue
        still_counted()  # Once sent, a choice is not sent again. Its result is still withheld.
        return dict(result, interested=interested)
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
    for item in listing:
        key, version = item["id"], public_version(item)
        count = counts.get(_key(desk, key, version))
        if not count or item.get("private_feature"):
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
