"""Bundle the owner build and the authored fixture only. No local settings or real data."""

import argparse
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from build_editorial_check import ROOT, build


def bundle(deps, out, web, *, operations=False, order_pdf=None):
    if not (web / "index.html").is_file() or not any(
        b"/owner.json" in f.read_bytes() for f in web.rglob("*.js")
    ):
        raise ValueError("Build with NEXT_PUBLIC_PJT03_OWNER=1")
    marked = b'name="pjt03-operations" content="1"' in (web / "index.html").read_bytes()
    if operations != marked:
        raise ValueError("Check NEXT_PUBLIC_PJT03_OPERATIONS for this bundle")
    files = {
        p.relative_to(ROOT).as_posix(): p
        for p in (ROOT / "src/pjt03").rglob("*.py")
        if not p.is_symlink()
    }
    for p in (
        "config/topics.json",
        "config/lectures.json",
        "contracts/openapi.yaml",
        "tests/fixtures/news/synthetic.json",
    ):
        files[p] = p
    if operations:
        from course_catalog import assigned_catalog

        if order_pdf is None:
            raise ValueError("An assigned course appendix is required for operations")
        files["config/lectures.json"] = assigned_catalog(order_pdf)
        files.pop("tests/fixtures/news/synthetic.json")
        files["config/mechanisms.json"] = "config/mechanisms.json"
        for stage in (
            "select",
            "article",
            "question",
            "check",
            "paper",
            "release",
            "secondary",
            "secondary-select",
            "release-article",
            "release-check",
            "release-grounding",
            "release-grounding-detail",
            "bulletin-article",
            "bulletin-basis",
            "bulletin-detail",
            "release-example",
            "release-evidence",
            "rewrite",
            "record-article",
            "record-brief",
            "daily-check",
            "daily-check-detail",
            "daily-article-detail",
            "number-check",
            "mechanism-article",
            "mechanism-check",
            "mechanism-revision",
            "daily-article",
            "daily-article-v1",
            "daily-select",
            "release-select",
            "release-select-v2",
        ):
            path = f"prompts/{stage}.txt"
            files[path] = path
        css = "src/pjt03/daily/assets/daily.css"
        files[css] = css
        files["public/index.html"] = (web / "index.html").resolve()
    for f in (web / "_next/static").rglob("*"):
        if f.is_file() and not f.is_symlink() and f.suffix in (".js", ".css", ".woff2"):
            files["public/" + f.relative_to(web).as_posix()] = f.resolve()
    files["public/newsreader-OFL.txt"] = (web / "newsreader-OFL.txt").resolve()
    files["public/icon.svg"] = (web / "icon.svg").resolve()
    build(
        deps,
        out,
        sources=files,
        packages=(
            "attr",
            "attrs",
            "defusedxml",
            "jsonschema",
            "jsonschema_specifications",
            "referencing",
            "rpds",
            "yaml",
        ),
    )
    if operations:
        with ZipFile(out, "a", compression=ZIP_DEFLATED) as archive:
            archive.writestr(
                "bootstrap.py",
                """import sys
sys.path.insert(0,"/var/task/src")
from pjt03.operations.api import web, admin
from pjt03.operations.worker import job, morning
from pjt03.operations.manual_job import handler as editor
from pjt03.operations.watch import handler as watch
""",
            )
        return
    index = (
        (web / "index.html")
        .read_bytes()
        .replace(b"<head>", b'<head><meta name="pjt03-edition" content="owner">', 1)
    )
    with ZipFile(out, "a", compression=ZIP_DEFLATED) as archive:
        archive.writestr("public/index.html", index)
        archive.writestr(
            "bootstrap.py",
            """import sys
sys.path.insert(0,"/var/task/src")
from pjt03.entrypoints.journal import handler as job
from pjt03.entrypoints.journal_web import handler as web
""",
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("deps", "output", "web"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    bundle(args.deps, args.output, args.web)
