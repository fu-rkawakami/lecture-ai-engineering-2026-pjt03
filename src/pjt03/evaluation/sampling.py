"""Select the precommitted comparison days, then the independent tune/final sets."""

from collections import Counter, defaultdict
from datetime import timedelta
from fractions import Fraction
from itertools import permutations
from statistics import median

from pjt03.collection.estimates import classify_item_mechanical
from pjt03.collection.feed import canonical_url, in_window
from pjt03.common.clock import CANDIDATE_END, CANDIDATE_START, EPOCH, JST, millis, observation_day
from pjt03.common.config import digest, encoded
from pjt03.evaluation import OBSERVATION, flag, integer, ratio, require, seal, text, unseal

QUOTAS = {
    "final": {"related": 30, "ai": 5, "other": 5},
    "tune": {"related": 15, "ai": 3, "other": 2},
}


def identities(row):
    # Article and official URLs share a namespace. Event IDs are human-assigned.
    urls = [row["canonical_url"]]
    if row.get("official"):
        urls.append(row["official"])
    return {"url:" + canonical_url(text(url), ()) for url in urls} | {"event:" + text(row["event"])}


def identity_hashes(row):
    return {digest(s.encode()) for s in identities(row)}


def components(rows, *, identify=identities):
    """Join transitive matches, including a manual alias spanning two URLs."""
    parent = {}

    def root(key):
        while key != parent.setdefault(key, key):
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    for row in rows:
        keys = identify(row)
        target = min(map(root, keys))
        for key in keys:
            parent[root(key)] = target
    groups = defaultdict(list)
    for row in rows:
        groups[root(min(identify(row)))].append(row)
    return groups.values()


def representative(group):
    return min(
        group,
        key=lambda x: (
            not flag(x["primary"]),
            integer(x["published_at"]),
            canonical_url(text(x["canonical_url"]), ()),
            text(x["version_id"]),
            encoded(x),
        ),
    )


def validate(row):
    require(integer(row["published_at"]) <= integer(row["fetched_at"]))
    for key in ("source", "language", "version_id"):
        text(row[key])
    flag(row["primary"])
    identities(row)


def mix(rows):
    return Counter((r["source"], r["language"]) for r in rows)


def distance(a, b):
    n, m = a["count"], b["count"]
    total = abs(n - m) + abs(Fraction(a["out"], n) - Fraction(b["out"], m))
    return (
        total
        + sum(
            abs(Fraction(a["mix"][k], n) - Fraction(b["mix"][k], m))
            for k in a["mix"].keys() | b["mix"].keys()
        )
        / 2
    )


def comparison(data):
    require(flag(data["closed"]))
    good = set(data["complete_days"])
    require(good.issubset(OBSERVATION))
    dev = set().union(*(identity_hashes(r) for r in data["development"]))
    days = defaultdict(list)
    aliases = {}
    for group in components(data["observe"]):
        combined = set().union(*(identity_hashes(r) for r in group))
        for r in group:
            aliases[id(r)] = combined
    for row in data["observe"]:
        validate(row)
        require(in_window("observe", row["published_at"]))
        day = observation_day(EPOCH + timedelta(milliseconds=row["published_at"])).isoformat()
        days[day].append(row)
    skipped = {d: "incomplete" for d in OBSERVATION if d not in good}
    stats = {}
    ids = {}
    frozen = {}
    for day in sorted(good):
        original = days[day]
        ids[day] = set().union(*(aliases[id(r)] for r in original))
        reps = [representative(g) for g in components(original)]
        estimates = Counter(
            classify_item_mechanical(r["title"], r["categories"], r.get("announce_type"))
            for r in reps
        )
        stats[day] = dict(
            count=len(reps),
            out=estimates["likely_out"],
            unknown=estimates["unknown"],
            mix=mix(reps),
        )
        # Never emit a title, a URL, or an abstract for a comparison day.
        frozen[day] = sorted(digest(encoded(r)) for r in original)
        if not reps:
            skipped[day] = "zero"
        elif ids[day] & dev or any(flag(r["seen"]) for r in original):
            skipped[day] = "used"
    mid = median(a["count"] for a in stats.values()) if stats else None
    count = sum(a["count"] for a in stats.values())
    out = sum(a["out"] for a in stats.values())

    def rank(d):
        s = stats[d]
        return (
            abs(s["count"] - mid),
            abs(Fraction(s["out"], s["count"]) - Fraction(out, count)),
            d,
        )

    chosen = []
    used = set()
    for day in sorted(good - skipped.keys(), key=rank):
        if ids[day] & used:
            skipped[day] = "overlap"
        elif len(chosen) == 6:
            skipped[day] = "limit"
        else:
            chosen.append(day)
            used.update(ids[day])

    def score(order):
        return sum(
            distance(stats[x], stats[y]) for x, y in zip(order[::2], order[1::2], strict=False)
        ), order

    ordered = min(permutations(chosen), key=score)
    groups = []
    for i, d in enumerate(ordered):
        groups.append(
            dict(
                day=d,
                pair=i // 2 + 1,
                mode=("manual", "tool", "tool", "manual")[i % 4],
                count=stats[d]["count"],
                items=frozen[d],
            )
        )
    return seal(
        dict(
            kind="compare",
            groups=groups,
            skipped=skipped,
            excluded_ids=sorted(used),
            development_ids=sorted(dev),
            median_candidates=mid,
            all_out=ratio(out, count),
            unknown=sum(s["unknown"] for s in stats.values()),
            chosen_out=ratio(
                sum(stats[d]["out"] for d in chosen), sum(stats[d]["count"] for d in chosen)
            ),
            missing=6 - len(chosen),
        )
    )


def breakdown(rows):
    return {k: dict(Counter(row[k] for row in rows)) for k in ("source", "language", "week")}


def week(row):
    return (EPOCH + timedelta(milliseconds=row["published_at"])).astimezone(JST).strftime("%G-W%V")


def sample_order(data):
    evidence = data.get("coverage")
    if evidence is not None:
        require(evidence["sha256"] == digest(encoded(evidence["slots"])))
        require(
            flag(evidence["complete"])
            == all(s["state"] in ("OK", "ZERO", "RECOVERED") for s in evidence["slots"])
        )
        require(len(evidence["slots"]) == (36 if flag(data["extended"]) else 29))
    compare = unseal(data["compare"], "compare")
    reserved = set(compare["excluded_ids"])
    dev = set().union(*(identity_hashes(r) for r in data["development"]))
    require(set(compare["development_ids"]) <= dev and not reserved & dev)
    reserved.update(dev)
    extended = flag(data["extended"])
    end = CANDIDATE_END + timedelta(days=7 if extended else 0)
    rows = data["candidates"]
    sources = set(map(text, data["sources"]))
    require(sources)
    for r in rows:
        validate(r)
        require(millis(CANDIDATE_START) <= r["published_at"] < millis(end))
        require(r["source"] in sources and not flag(r["model_used"]))
    selected = []
    exclusions = Counter()
    for g in components(rows):
        if any(identity_hashes(r) & reserved for r in g):
            exclusions["overlap"] += len(g)
            continue
        usable = [r for r in g if flag(r["usable"])]
        exclusions["unusable"] += len(g) - len(usable)
        if not usable:
            continue
        exclusions["duplicate"] += len(usable) - 1
        rep = representative(usable)
        url = canonical_url(rep["canonical_url"], ())
        selected.append(
            dict(
                id=digest(("PJT03|" + url).encode()),
                canonical_url=url,
                event=rep["event"],
                version_id=rep["version_id"],
                source=rep["source"],
                language=rep["language"],
                week=week(rep),
            )
        )
    selected.sort(key=lambda x: (x["id"], x["canonical_url"]))
    # The caller retains the immutable input records, including any excluded aliases.
    return seal(
        dict(
            kind="order",
            **({"coverage": evidence} if evidence is not None else {}),
            extended=extended,
            reserved=digest(encoded(sorted(reserved))),
            collected=breakdown([dict(r, week=week(r)) for r in rows]),
            rows=selected,
            exclusions=dict(exclusions),
            sources=sorted(sources),
            compare=data["compare"]["sha256"],
            inputs=sorted(digest(encoded(r)) for r in rows),
        )
    )


def check_label(label):
    require(label["class"] in QUOTAS["final"])
    lectures = label["lectures"]
    require(isinstance(lectures, list) and len(set(lectures)) == len(lectures))
    require(all(integer(n, 1) <= 13 for n in lectures))
    require(bool(lectures) == (label["class"] == "related"))
    text(label["reason"])
    text(label["facts"])
    if label["topic"] is not None:
        require(lectures and label["topic"] in {f"K{i:02}" for i in range(1, 16)})


def split(data):
    manifest = unseal(data["order"], "order")
    if manifest["extended"]:
        prior = unseal(data["prior"], "split")
        require(
            prior["state"] == "extend"
            and prior["compare"] == manifest["compare"]
            and prior["reserved"] == manifest["reserved"]
            and prior["sources"] == manifest["sources"]
        )
        require(Counter(prior["inputs"]) <= Counter(manifest["inputs"]))
    rows = manifest["rows"]
    labels = data["labels"]
    require(labels.keys() <= {r["id"] for r in rows})
    available = {k: v.copy() for k, v in QUOTAS.items()}
    output = {k: [] for k in available}
    checked = {}
    for row in rows:
        if not any(any(v.values()) for v in available.values()):
            break
        key = row["id"]
        label = labels[key]
        check_label(label)
        checked[key] = label
        for phase, slots in available.items():
            if slots[label["class"]]:
                output[phase].append(dict(**row, label=label))
                slots[label["class"]] -= 1
                break
    missing = any(any(v.values()) for v in available.values())
    state = "extend" if missing and not manifest["extended"] else "fixed"
    if state == "extend":
        output = {"final": [], "tune": []}
    return seal(
        dict(
            kind="split",
            state=state,
            order=data["order"]["sha256"],
            inputs=manifest["inputs"],
            sources=manifest["sources"],
            compare=manifest["compare"],
            reviewed=digest(encoded(checked)),
            reserved=manifest["reserved"],
            collected=manifest["collected"],
            extracted={k: breakdown(v) for k, v in output.items()},
            missing=available,
            **output,
        )
    )
