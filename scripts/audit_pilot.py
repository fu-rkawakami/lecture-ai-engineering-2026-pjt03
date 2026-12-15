"""Reconcile a private development pilot without exporting titles or identifiers."""

import argparse
import json
from pathlib import Path

from pjt03.editorial.selection import ROOT
from pjt03.evaluation.pilot import audit


def read(path):
    file = path.resolve(strict=True)
    if file.is_relative_to(ROOT) or not file.is_file():
        raise ValueError
    return json.loads(file.read_bytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--papers", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--first", type=Path)
    args = parser.parse_args()
    try:
        results = audit(
            read(args.papers), read(args.report), read(args.first) if args.first else None
        )
    except Exception:
        raise SystemExit("PILOT_AUDIT_FAILED") from None
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
