"""Exercise the preflight on a disposable Git repository."""

import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/check_submission.py"


def test_submission_index_and_removed_history(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    def check(expected):
        result = subprocess.run([sys.executable, SCRIPT], cwd=tmp_path, capture_output=True)
        assert result.returncode == expected
        assert b"secret_patterns=" in result.stdout and not result.stderr
        assert b"AGENTS.override.md" not in result.stdout
        assert b"private.json" not in result.stdout and b"sk-" not in result.stdout

    git("init")
    readme = tmp_path / "README.md"
    readme.write_text((SCRIPT.parents[1] / "README.md").read_text())
    git("add", ".")
    git("-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-m", "base")
    check(0)
    (tmp_path / ".gitignore").write_bytes((SCRIPT.parents[1] / ".gitignore").read_bytes())
    for relative in ("AGENTS.override.md", "web/AGENTS.override.md"):
        private = tmp_path / relative
        private.parent.mkdir(exist_ok=True)
        private.write_text("fixture")
        git("check-ignore", "--quiet", relative)
        git("add", "-f", relative)
        check(1)
        private.unlink()
        git("add", "-u")
        check(0)
    (tmp_path / ".gitignore").unlink()
    base = readme.read_text()
    for heading, expected in [
        ("### 特に評価してほしいポイント", 0),
        ("工夫したポイント", 1),
        ("### その他", 1),
        ("", 1),
    ]:
        readme.write_text(base.replace("### 工夫したポイント", heading))
        git("add", ".")
        check(expected)
    readme.write_text(base.replace("## 最終課題での取り組み", "### 最終課題での取り組み"))
    git("add", ".")
    check(1)
    readme.write_text(base)
    for filename in ("index.sqlite", "index.sqlite-shm", "index.sqlite-wal", "index.sqlite.zip"):
        item = tmp_path / filename
        item.write_bytes(b"fixture")
        git("add", "-A")
        check(1)
        item.unlink()
    item = tmp_path / "labels.private.json"
    item.write_text("{}")
    git("add", ".")
    check(1)
    item.unlink()
    item = tmp_path / "note.txt"
    item.write_text("sk-" + "A" * 56)
    git("add", "-A")
    check(1)
    git("-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-m", "example")
    item.unlink()
    git("add", "-A")
    check(1)
