"""Build isolated Linux Lambda ZIPs. Explicit allowlists keep model calls and keys out."""

import argparse
from pathlib import Path

from build_editorial_check import PACKAGES, build

WATCH = ("common/clock", "entrypoints/observation_watch")
CANDIDATE = (
    "common/clock",
    "common/config",
    "common/diagnostics",
    "common/rehearsal",
    "common/result",
    "adapters/aws",
    "adapters/dynamo",
    "adapters/feed_http",
    "administration/policy",
    "collection/feed",
    "collection/materials",
    "collection/snapshot",
    "daily/early",
    "run_control/policy",
    "daily/window",
    "daily/harvest",
    "daily/inbox",
    "editorial/events",
    "entrypoints/candidate",
)


def bundle(job, deps, output):
    modules = {"watch": WATCH, "candidate": CANDIDATE}[job]
    names = {"__init__", *modules, *(name.split("/")[0] + "/__init__" for name in modules)}
    files = {f"pjt03/{p}.py": f"src/pjt03/{p}.py" for p in sorted(names)}
    build(
        deps,
        output,
        sources=files,
        packages=(*PACKAGES, "defusedxml") if job == "candidate" else PACKAGES,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job", choices=("watch", "candidate"))
    parser.add_argument("deps", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    bundle(args.job, args.deps, args.output)
