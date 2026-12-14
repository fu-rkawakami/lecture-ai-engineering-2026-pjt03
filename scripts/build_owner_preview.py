"""Package fixed synthetic pages. Never copy a preview directory or live settings."""

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from pjt03.entrypoints import owner_preview, preview

ROOT = Path(__file__).resolve().parents[1]


def build(target: Path) -> None:
    if target.is_symlink() or target.suffix != ".zip":
        raise ValueError("Expected an unlinked ZIP path")
    index, sources = preview.build_pages()
    files = {
        "owner_preview.py": Path(owner_preview.__file__).read_bytes(),
        "index.html": index.encode(),
        "sources.html": sources.encode(),
    }
    with ZipFile(target, "w") as archive:
        for name, data in files.items():
            entry = ZipInfo(name)
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, data, compress_type=ZIP_DEFLATED)


if __name__ == "__main__":
    target = ROOT / "preview" / "owner.zip"
    target.parent.mkdir(exist_ok=True)
    build(target)
