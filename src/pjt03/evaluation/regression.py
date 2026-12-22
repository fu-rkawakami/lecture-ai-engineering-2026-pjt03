"""Private development cases. No network, model permissions, article text or gold labels."""

import re
from collections import Counter
from datetime import date

from pjt03.common.config import digest, encoded
from pjt03.evaluation import integer, ratio, require, seal, text, unseal

TARGET = {"paper": 20, "product": 20, "weak": 10}
KIND = "december-regression-v1"
CAPS = (4096, 8192, 12288)
COMPLETE = {"pass", "judge_hold", "validation_hold"}
OUTCOMES = COMPLETE | {"output_limit", "invalid", "unknown"}


def _sha(value):
    require(re.fullmatch("[a-f0-9]{64}", text(value)))
    return value


def _case(row):
    keys = {"event", "group", "source", "day", "ref", "input_sha256"}
    if row["source"] == "arxiv":
        keys.update({"primary", "includes_cl"})
    require(set(row) == keys)
    require(re.fullmatch("[a-z0-9-]{1,96}", text(row["event"])))
    group = text(row["group"])
    require(group in TARGET)
    source = text(row["source"])
    ref = text(row["ref"])
    day = date.fromisoformat(text(row["day"]))
    # Date-only inventory. Submission dates are not evidence of announcement dates.
    require(day.isoformat() == row["day"] and date(2026, 12, 1) <= day <= date(2026, 12, 12))
    if source == "arxiv":
        require(group != "product" and re.fullmatch(r"2612\.\d{5}v1", ref))
        require(
            row["primary"] in ("cs.DL", "cs.IR", "cs.LG", "cs.CV") and row["includes_cl"] is False
        )
    else:
        require(group != "paper" and source in {"curve", "cloud", "gcprss"})
        require(re.fullmatch(r"[A-Za-z0-9._ /()-]{1,160}", ref))
    _sha(row["input_sha256"])


def inventory(data):
    """Freeze a reviewed shortlist, preserving every shortfall and excluded alias."""
    require(set(data) == {"cases", "excluded"})
    rows = data["cases"]
    require(type(rows) is list and rows and type(data["excluded"]) is list)
    for r in [*rows, *data["excluded"]]:
        _case(r)
    for identity in (
        lambda r: r["event"],
        lambda r: (r["source"], r["ref"]),
        lambda r: r["input_sha256"],
    ):
        chosen = {identity(r) for r in rows}
        require(len(chosen) == len(rows) and chosen.isdisjoint(map(identity, data["excluded"])))
    sizes = Counter(r["group"] for r in rows)
    missing = {k: n - sizes[k] for k, n in TARGET.items()}
    require(min(missing.values()) >= 0)
    return seal(
        dict(
            kind=KIND,
            provisional_groups=True,
            cases=sorted(rows, key=encoded),
            shortfall=missing,
            excluded_sha256=digest(encoded(sorted(data["excluded"], key=encoded))),
        )
    )


def _manifest(value):
    m = unseal(value, KIND)
    checked = inventory({"cases": m["cases"], "excluded": []})
    require(m["provisional_groups"] is True and m["shortfall"] == checked["shortfall"])
    _sha(m["excluded_sha256"])
    return m


def _ref_key(r):
    source, ref = text(r["source"]), text(r["ref"])
    if source == "arxiv":
        require(re.fullmatch(r"\d{4}\.\d{5}(?:v[1-9]\d*)?", ref))
        return source, ref.split("v")[0]
    return source, ref


def separation_check(data):
    """Fail closed on a known collision before using another set. Do not reveal its labels."""
    require(set(data) == {"manifest", "records"})
    rows = _manifest(data["manifest"])["cases"]
    records = data["records"]
    require(type(records) is list and records)
    events = {r["event"] for r in rows}
    refs = {_ref_key(r) for r in rows}
    hashes = {r["input_sha256"] for r in rows}
    for r in records:
        require(set(r) == {"event", "source", "ref", "input_sha256"})
        require(text(r["event"]) not in events and _ref_key(r) not in refs)
        require(_sha(r["input_sha256"]) not in hashes)
    return seal(
        dict(
            kind="regression-separation-v1",
            checked=len(records),
            manifest_sha256=data["manifest"]["sha256"],
            records_sha256=digest(encoded(records)),
        )
    )


def _arm(arm, cases):
    require(set(arm) == {"cap", "settings_sha256", "attempts"})
    _sha(arm["settings_sha256"])
    cap = integer(arm["cap"])
    require(cap in CAPS and type(arm["attempts"]) is list)
    results = {}
    for r in arm["attempts"]:
        require(
            set(r)
            == {
                "event",
                "input_sha256",
                "draft_sha256",
                "result",
                "visible",
                "thinking",
                "micro_usd",
            }
        )
        event = text(r["event"])
        require(event in cases and event not in results and cases[event] == r["input_sha256"])
        _sha(r["draft_sha256"])
        result = text(r["result"])
        require(result in OUTCOMES)
        if result == "unknown":
            require(all(r[k] is None for k in ("visible", "thinking", "micro_usd")))
        else:
            used = integer(r["visible"]) + integer(r["thinking"])
            # A reported limit can precede the cap. Token count alone is not a finish reason.
            require(used <= cap)
            require(result not in COMPLETE or r["visible"] > 0)
            integer(r["micro_usd"])
        results[event] = r
    return results


def _summary(rows):
    counts = Counter(r["result"] for r in rows)
    settled = [r for r in rows if r["result"] != "unknown"]
    return dict(
        attempts=len(rows),
        completed=ratio(sum(counts[k] for k in COMPLETE), len(rows)),
        outcomes={k: counts[k] for k in sorted(OUTCOMES)},
        settled=len(settled),
        settled_micro_usd=sum(r["micro_usd"] for r in settled),
        settled_visible=sum(r["visible"] for r in settled),
        settled_thinking=sum(r["thinking"] for r in settled),
    )


def cap_report(data):
    """Compare only paired attempts on matching paper drafts. Missing calls are not failures."""
    require(set(data) == {"manifest", "mode", "availability", "before", "after"})
    require(data["mode"] in ("measurement", "synthetic"))
    manifest = _manifest(data["manifest"])
    cases = {r["event"]: r["input_sha256"] for r in manifest["cases"] if r["group"] == "paper"}
    availability = data["availability"]
    require(type(availability) is dict and availability.keys() == cases.keys())
    reasons = Counter(text(v) for v in availability.values())
    require(reasons.keys() <= {"ready", "policy", "version", "overlap", "no_draft", "unverified"})
    eligible = {k: v for k, v in cases.items() if availability[k] == "ready"}
    before, after = data["before"], data["after"]
    a, b = _arm(before, eligible), _arm(after, eligible)
    require(before["cap"] < after["cap"] and before["settings_sha256"] == after["settings_sha256"])
    common = a.keys() & b.keys()
    require(all(a[k]["draft_sha256"] == b[k]["draft_sha256"] for k in common))
    uncertain = {k for k in common if "unknown" in (a[k]["result"], b[k]["result"])}
    common = common - uncertain
    completed_a = {k for k in common if a[k]["result"] in COMPLETE}
    completed_b = {k for k in common if b[k]["result"] in COMPLETE}

    def metrics(arm, results):
        return dict(
            cap=arm["cap"],
            reached=ratio(len(results), len(cases)),
            eligible_untried=len(eligible) - len(results),
            overall=_summary(list(results.values())),
            paired=_summary([results[k] for k in common]),
        )

    return seal(
        dict(
            kind="check-cap-comparison-v1",
            mode=data["mode"],
            manifest_sha256=data["manifest"]["sha256"],
            input_hash=digest(encoded(data)),
            before=metrics(before, a),
            after=metrics(after, b),
            provisional_groups=True,
            paper_target=TARGET["paper"],
            eligible=ratio(len(eligible), len(cases)),
            unavailable={k: v for k, v in reasons.items() if k != "ready"},
            shortfall=manifest["shortfall"],
            unmatched=len(a.keys() ^ b.keys()),
            unresolved_pairs=len(uncertain),
            paired=len(common),
            full_coverage=len(common) == TARGET["paper"],
            newly_completed=len(completed_b - completed_a),
            no_longer_completed=len(completed_a - completed_b),
            lost_passes=sum(a[k]["result"] == "pass" and b[k]["result"] != "pass" for k in common),
            gained_passes=sum(
                a[k]["result"] != "pass" and b[k]["result"] == "pass" for k in common
            ),
        )
    )
