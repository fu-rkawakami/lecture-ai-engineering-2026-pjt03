"""Build tagged judge replies from fact and row positions, for the fictional tests only."""

from pjt03.editorial.units import split_source


def tagged(rows, facts):
    """Write each fact position as all of its unit tags, and each premise row as its sentence."""
    units = split_source(facts)
    claims = {}
    for row in rows:
        if row["kind"] == "fact":
            tags = [u.tag for n in row["evidence"] for u in units if u.fact == n]
            tags += [f"S9{n:02}" for n in row["evidence"] if not 0 <= n < len(facts)]
        else:
            known = range(len(rows))
            tags = [
                f"A{rows[i]['sentence'] + 1:02}" if i in known else "A99"
                for i in row["premise_ids"]
            ]
        tag = f"A{row['sentence'] + 1:02}"
        claim = claims.setdefault(tag, dict(tag=tag, verdicts=[]))
        claim["verdicts"].append(
            dict(kind=row["kind"], verdict=row["verdict"], evidence=tags, reason=row["reason"])
        )
    return list(claims.values())


def shift(verdict):
    """Move a fact to the next unit when a heading precedes the usual two facts."""
    if verdict["kind"] == "fact":
        verdict["evidence"] = [f"S{int(tag[1:]) + 1:03}" for tag in verdict["evidence"]]


def untagged(payload):
    """The same source_data for every stage, without the tags that only the judge receives."""
    facts = payload["source_data"]["facts"]
    text = [f if isinstance(f, str) else f[1] for f in facts]
    return dict(payload["source_data"], facts=" ".join(text))
