"""Offline F02 preflight. Neither switch on model access nor export prompts or labels."""

import argparse
import json
import sys
from hashlib import file_digest
from pathlib import Path
from zipfile import ZipFile

from course_catalog import assigned_catalog

from pjt03.common.config import digest, encoded
from pjt03.editorial.course_index import _load, query_for, rank
from pjt03.editorial.paper_pilot import TOPICS, Hold, inputs, load_batch
from pjt03.evaluation import integer, ratio, require
from pjt03.evaluation.__main__ import reject, unique


def candidates_for(event, catalog, corpus):
    # A baseline that does not fit invalidates the comparison.
    fields = dict(lectures=catalog, topics=TOPICS)
    prompt, data = inputs(event, "select", daily=True, **fields)
    matches = rank(*corpus, query_for(event))
    candidates = [m["lecture"] for m in matches]
    if not matches:
        return [], False
    try:
        expanded, payload = inputs(event, "select", daily=True, course_matches=matches, **fields)
    except Hold as exc:
        if exc.reason != "INPUT_TOO_LARGE":
            raise
        return candidates, False
    require(expanded.startswith(prompt))
    body = json.loads(payload)
    require(body.pop("course_matches") == matches and body == json.loads(data))
    return candidates, True


def check(batch, reference, corpus, catalog):
    require(reference.keys() == {"batch_sha256", "reference", "by_version"})
    require(reference["reference"] in ("human", "assisted"))
    events = load_batch(batch, reference["batch_sha256"])
    labels = reference["by_version"]
    require(labels.keys() == {event.lead.version for event in events})
    require(catalog.keys() == {str(n) for n in range(1, 14)})
    hits = top = covered = included = overflow = usable = 0
    outside = {"unindexed": [0, 0], "unrelated": [0, 0]}
    for event in events:
        candidates, fits = candidates_for(event, catalog, corpus)
        included += fits
        overflow += bool(candidates) and not fits
        expected = integer(labels[event.lead.version])
        require(expected <= 13)
        if 1 <= expected <= 8:
            covered += 1
            top += candidates[:1] == [expected]
            hits += expected in candidates
            usable += fits and expected in candidates
        else:
            group = "unindexed" if expected else "unrelated"
            outside[group][0] += fits
            outside[group][1] += 1
    return dict(
        mode="retrieval_only",
        reference=reference["reference"],
        papers=len(events),
        indexed_top1=ratio(top, covered),
        indexed_top3=ratio(hits, covered),
        indexed_usable_top3=ratio(usable, covered),
        outside_hints_fit={name: ratio(*counts) for name, counts in outside.items()},
        hints_fit=included,
        hints_too_large=overflow,
        no_hits=len(events) - included - overflow,
    )


def read(path):
    return json.loads(
        path.read_text(encoding="utf-8"), object_pairs_hook=unique, parse_constant=reject
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("archive", "index", "order-pdf", "batch", "reference"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    try:
        with ZipFile(args.archive) as archive:
            require(archive.namelist().count("data/index.sqlite") == 1)
            with archive.open("data/index.sqlite") as stream:
                checksum = file_digest(stream, "sha256").hexdigest()
        mapping = tuple((f"lecture-{i:02}", i) for i in range(1, 9))
        corpus = _load(args.index.resolve(strict=True), checksum, "aie-2026", mapping)
        reference = read(args.reference)
        catalog = assigned_catalog(args.order_pdf)
        report = check(read(args.batch), reference, corpus, json.loads(catalog))
        report["sha256"] = dict(
            batch=reference["batch_sha256"],
            index=checksum,
            reference=digest(encoded(reference)),
            catalog=digest(catalog),
        )
    except Exception:
        sys.exit("Course retrieval preflight failed. Check private inputs and versions.")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
