"""Package the isolated, authenticated operations stack without demo data."""

import argparse
from pathlib import Path

from build_journal import bundle

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("deps", "output", "web"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--order-pdf", type=Path, required=True)
    args = parser.parse_args()
    bundle(args.deps, args.output, args.web, operations=True, order_pdf=args.order_pdf)
