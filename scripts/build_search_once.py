"""Offline package for the isolated synchronous search. No UI, prompts, fixtures or secrets."""

import argparse
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from build_editorial_check import ROOT, build


def bundle(deps, output):
    files = {
        p.relative_to(ROOT).as_posix(): p
        for p in (ROOT / "src/pjt03").rglob("*.py")
        if not p.is_symlink()
    }
    for item in ("config/lectures.json", "config/topics.json"):
        files[item] = item
    build(deps, output, sources=files, packages=("defusedxml",))
    with ZipFile(output, "a", compression=ZIP_DEFLATED) as z:
        z.writestr(
            "bootstrap.py",
            'import sys\nsys.path.insert(0,"/var/task/src")\nfrom pjt03.entrypoints.search_once import search_once\n',
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deps", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    bundle(args.deps, args.output)
