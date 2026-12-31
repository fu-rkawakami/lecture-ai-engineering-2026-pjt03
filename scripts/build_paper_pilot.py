"""Package only pilot code, editorial rules, prompts, topics and locked dependencies."""

import argparse
from pathlib import Path

from build_editorial_check import PACKAGES, build
from course_catalog import assigned_catalog

MODULES = (
    "common/clock",
    "common/attribution",
    "common/config",
    "common/rehearsal",
    "collection/feed",
    "adapters/aws",
    "adapters/dynamo",
    "adapters/models",
    "editorial/events",
    "editorial/calendar_dates",
    "editorial/numeric_notation",
    "editorial/token_rates",
    "editorial/checks",
    "editorial/claims",
    "editorial/response",
    "editorial/selection",
    "editorial/units",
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


def bundle(deps: Path, output: Path, order_pdf: Path | None):
    # Keep src/ in the archive so editorial.selection.ROOT resolves to the ZIP root.
    names = {"__init__", *MODULES, *(name.split("/")[0] + "/__init__" for name in MODULES)}
    paths = [f"src/pjt03/{name}.py" for name in sorted(names)]
    sources = {p: p for p in (*paths, *RULES)}
    if order_pdf:
        sources["config/lectures.json"] = assigned_catalog(order_pdf)
    build(deps, output, sources=sources, packages=(*PACKAGES, "defusedxml"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("deps", type=Path)
    parser.add_argument("output", type=Path)
    catalog = parser.add_mutually_exclusive_group(required=True)
    catalog.add_argument("--order-pdf", type=Path)
    catalog.add_argument("--fixture-only", action="store_true", help="Offline import test only")
    args = parser.parse_args()
    bundle(args.deps, args.output, args.order_pdf)
