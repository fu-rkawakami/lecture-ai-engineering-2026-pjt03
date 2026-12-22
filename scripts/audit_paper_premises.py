"""Replay development proofs offline. Only aggregate counts leave this process."""

import argparse
import json
from collections import Counter
from pathlib import Path

from pjt03.common.config import Hold, digest, encoded
from pjt03.editorial.claims import PremiseGap, reference, verify_claims
from pjt03.editorial.saved_papers import check_draft, checked_rows, proof_claims
from pjt03.reader.drafts import DraftShelf


def audit(batch: Path, report: Path):
    shelf = DraftShelf(batch, report)
    archive = json.loads(report.read_bytes())
    pairs = checked_rows(json.loads(batch.read_bytes()), archive)
    counts = Counter(inputs=len(pairs))
    injected = Counter()
    grants = (digest(encoded(archive["policy"])),)
    for event, row in pairs:
        if row["status"] != "DRAFT" or "question" not in row:
            continue
        # Checks the original proof, topic version and question before any perturbation.
        paper = check_draft(event, row, archive["policy"])
        counts["verified_papers"] += 1
        claims = proof_claims(row["proof"])
        counts["claims"] += len(claims)
        ref = reference(paper.selection, paper.article, grants)
        previous = None
        other_fact = None
        for i, claim in enumerate(claims):
            field = row["proof"]["claims"][i]["field"]
            if claim["kind"] == "fact":
                if field != "summary":
                    other_fact = i
                continue
            counts["inferences"] += 1
            changes = {"MISSING_PREMISE": []}
            if other_fact is not None:
                changes["NO_SUMMARY_REFERENCE"] = [other_fact]
            if previous is not None:
                changes["INFERENCE_REFERENCE"] = [previous]
            previous = i
            for category, refs in changes.items():
                altered = claims.copy()
                altered[i] = dict(claim, premise_ids=refs)
                try:
                    verify_claims(
                        paper.article, paper.selection, grants, dict(reference=ref, claims=altered)
                    )
                except PremiseGap as exc:
                    if exc.detail != dict(field=field, category=category):
                        raise Hold("DIAGNOSTIC_MISMATCH") from None
                    injected[category] += 1
                else:
                    raise Hold("DIAGNOSTIC_MISMATCH")
    if counts["verified_papers"] != len(shelf.entries) or not all(
        e.current() for e in shelf.entries
    ):
        raise Hold("ARCHIVE_CHANGED")
    required = {"MISSING_PREMISE", "NO_SUMMARY_REFERENCE", "INFERENCE_REFERENCE"}
    if not counts["verified_papers"] or not counts["inferences"] or set(injected) != required:
        raise Hold("INSUFFICIENT_COVERAGE")
    return dict(original=dict(counts), injected_only=dict(injected))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    parser.add_argument("report", type=Path)
    opts = parser.parse_args()
    try:
        result = audit(opts.batch, opts.report)
    except Exception:
        raise SystemExit("Cannot verify the development archive or diagnostics.") from None
    print(json.dumps(result, sort_keys=True))
