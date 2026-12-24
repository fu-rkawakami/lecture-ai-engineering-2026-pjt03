"""Inspect one public feed. Output only canonical links and publication dates or counts."""

import argparse
import json
from datetime import date

from pjt03.discovery.press import SOURCES, counts, inventory, read


def parse(source, data):
    return inventory(source, data)[0]


def fetch(source):
    return read(source)[0]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=SOURCES)
    parser.add_argument("--counts", nargs=2, type=date.fromisoformat, metavar=("FIRST", "LAST"))
    parser.add_argument("--product-only", action="store_true", help="OpenAI Product / Release only")
    args = parser.parse_args()
    if args.product_only and args.source != "openai":
        parser.error("--product-only requires openai")
    if args.counts and args.counts[0] > args.counts[1]:
        parser.error("invalid date range")
    links, total = read(args.source, product_only=args.product_only)
    if args.counts:
        print(json.dumps(dict(total=total, distinct=len(links), **counts(links, *args.counts))))
    else:
        for url, published in links.items():
            print(published.isoformat(), url)
