"""Build the editorial metadata check ZIP from source and a fresh locked dependency tree."""

import argparse
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (
    "pjt03/__init__.py",
    "pjt03/entrypoints/__init__.py",
    "pjt03/entrypoints/editorial_check.py",
)
PACKAGES = ("boto3", "botocore", "dateutil", "jmespath", "s3transfer", "urllib3", "six.py")


def build(deps: Path, output: Path, *, sources=None, packages=PACKAGES) -> None:
    if not deps.is_dir() or output.suffix != ".zip" or output.is_symlink():
        raise ValueError("Provide a dependency tree and a ZIP file path")
    paths = sources or {name: "src/" + name for name in SOURCE}
    files = {name: ROOT / path for name, path in paths.items()}
    for name in packages:
        package = deps / name
        if package.is_symlink() or not package.exists():
            raise ValueError("Missing or linked dependency")
        for path in package.rglob("*") if package.is_dir() else [package]:
            if path.is_symlink():
                raise ValueError("Unexpected dependency link")
            if path.is_file() and path.suffix != ".pyc" and "__pycache__" not in path.parts:
                files[path.relative_to(deps).as_posix()] = path
    with ZipFile(output, "w") as archive:
        for name, path in sorted(files.items()):
            entry = ZipInfo(name)
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, path.read_bytes(), compress_type=ZIP_DEFLATED)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("deps", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(args.deps, args.output)
