"""Print only dates and official links for a single explicitly requested feed."""

import argparse
import json

from pjt03.discovery.official_probe import PAGES, probe

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", choices=PAGES, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(probe(args.live)))
    except Exception:
        parser.exit(1, "Could not verify official feed\n")
