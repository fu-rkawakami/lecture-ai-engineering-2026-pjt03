"""Package only pilot code, editorial rules, prompts, topics and locked dependencies."""

import argparse
from pathlib import Path

from build_editorial_check import PACKAGES, build

MODULES = (
    "common/clock",
    "common/attribution",
    "common/config",
    "collection/feed",
    "adapters/aws",
    "adapters/dynamo",
    "adapters/models",
    "editorial/events",
    "editorial/calendar_dates",
    "editorial/checks",
    "editorial/claims",
    "editorial/response",
    "editorial/selection",
    "editorial/paper_pilot",
    "entrypoints/editorial_check",
    "entrypoints/paper_pilot",
    "run_control/allocations",
    "run_control/costs",
    "run_control/model_policy",
    "run_control/policy",
)
RULES = (
    "config/topics.json",
    "config/lectures.json",
    *(f"prompts/{step}.txt" for step in ("select", "article", "check", "question", "paper")),
)


def bundle(deps: Path, output: Path):
    # Keep src/ in the archive so editorial.selection.ROOT resolves to the ZIP root.
    names = {"__init__", *MODULES, *(name.split("/")[0] + "/__init__" for name in MODULES)}
    paths = [f"src/pjt03/{name}.py" for name in sorted(names)]
    build(
        deps, output, sources={p: p for p in (*paths, *RULES)}, packages=(*PACKAGES, "defusedxml")
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("deps", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    bundle(args.deps, args.output)
