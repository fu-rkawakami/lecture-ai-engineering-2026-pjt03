"""Check that the packaged handlers import without the repository on sys.path."""

import subprocess
import sys
import sysconfig
from pathlib import Path
from zipfile import ZipFile

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "builder, args, source_dir, entry",
    [
        ("build_intake.py", ["candidate"], ".", "candidate"),
        ("build_intake.py", ["watch"], ".", "observation_watch"),
        ("build_paper_pilot.py", ["--fixture-only"], "src", "paper_pilot"),
    ],
)
def test_packaged_handler(tmp_path, builder, args, source_dir, entry):
    # Include the SDK from the locked venv. -I -S prevents the import check
    # from falling back to either the working tree or installed packages.
    deps = Path(sysconfig.get_path("purelib"))
    archive = tmp_path / "handler.zip"
    subprocess.run(
        [sys.executable, ROOT / "scripts" / builder, *args, deps, archive],
        cwd=tmp_path,
        check=True,
        timeout=30,
    )
    unpacked = tmp_path / "lambda"
    with ZipFile(archive) as package:
        if entry == "paper_pilot":
            assert "src/pjt03/editorial/token_rates.py" in package.namelist()
        package.extractall(unpacked)
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-c",
            """
import importlib
import sys
from pathlib import Path

def offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo"):
        raise AssertionError(event)

sys.addaudithook(offline)
sys.path[:0] = [sys.argv[1], sys.argv[2]]
module = importlib.import_module("pjt03.entrypoints." + sys.argv[3])
for name, loaded in sys.modules.items():
    if name == "pjt03" or name.startswith("pjt03."):
        assert Path(loaded.__file__).is_relative_to(sys.argv[1]), name
assert callable(module.handler)
""",
            unpacked / source_dir,
            unpacked,
            entry,
        ],
        cwd=tmp_path,
        check=True,
        timeout=30,
    )
