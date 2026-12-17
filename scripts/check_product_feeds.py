# scripts/check_product_feeds.py
import argparse
import json
import sys
import time

from pjt03.discovery.runs import REQUESTS, durability, hub, safe_get


def _hit(h):
    return {
        "title": h.title,
        "day": h.day,
        "url": h.url,
        "attribution": h.attribution,
        "rank": h.rank,
    }


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--live", action="store_true")
    if not p.parse_args(argv).live:
        print(json.dumps({"live": False}))
        return 0
    out, failed = {}, False
    for route in ("durability", "hf_hub"):
        out[route] = {}
        try:
            for i, (slot, url) in enumerate(REQUESTS[route].items()):
                if route == "hf_hub" and i:
                    time.sleep(3)
                data = json.loads(safe_get(url, (url,)))
                if route == "durability":
                    through, hits = durability(data)
                    latest = sorted(hits, key=lambda h: h.day or "", reverse=True)[:5]
                    out[route][slot] = {
                        "count": len(hits),
                        "through": through,
                        "latest5": [_hit(h) for h in latest],
                    }
                else:
                    hits = hub(data, slot)
                    out[route][slot] = {"count": len(hits), "first5": [_hit(h) for h in hits[:5]]}
        except Exception:
            failed = True
            out[route]["error"] = "aborted"
    print(json.dumps(out))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
