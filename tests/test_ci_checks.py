import ast
import runpy
import subprocess
from pathlib import Path

import pytest
import yaml

_MOD = runpy.run_path(str(Path(__file__).resolve().parent.parent / "scripts" / "ci_checks.py"))
plan, detect = _MOD["plan"], _MOD["detect"]

ALL = {"python": True, "infra": True, "web": True}
NONE = {"python": False, "infra": False, "web": False}
WEB = {"python": False, "infra": False, "web": True}
PY = {"python": True, "infra": False, "web": False}
PY_INFRA = {"python": True, "infra": True, "web": False}
PY_WEB = {"python": True, "infra": False, "web": True}
SHARED = (
    "contracts/api.yaml",
    "web/src/generated/client.ts",
    "config/settings.yaml",
    "Makefile",
    ".github/workflows/ci.yml",
    "scripts/ci_checks.py",
    "prompts/system.txt",
    "pyproject.toml",
    "uv.lock",
    "sub/README.md",
    "other/unknown.txt",
)


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        ([], ALL),
        (["docs/guide.md"], NONE),
        (["docs/requirements.md"], PY),
        (["docs/requirements.md", "web/index.html"], PY_WEB),
        (["README.md"], NONE),
        (["docs/a.md", "README.md"], NONE),
        (["web/src/App.tsx"], WEB),
        (["web/tests/app.test.ts"], WEB),
        (["docs/a.md", "web/index.html"], WEB),
        (["src/app.py"], PY_INFRA),
        (["tests/test_app.py"], PY),
        (["docs/a.md", "src/app.py"], PY_INFRA),
        (["infra/main.tf"], PY_INFRA),
        (["src/app.py", "infra/main.tf"], PY_INFRA),
        (["src/app.py", "web/src/App.tsx"], ALL),
        (["tests/test_app.py", "web/src/App.tsx"], PY_WEB),
        (["infra/main.tf", "web/src/App.tsx"], ALL),
        (["docs/a.md", "web/src/generated/types.ts"], ALL),
        *(([p], ALL) for p in SHARED),
    ],
)
def test_plan(paths: list[str], expected: dict[str, bool]) -> None:
    assert plan(paths) == expected


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
    return proc.stdout.strip()


def _commit(repo: Path, msg: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


def _init_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    for d in ("src", "web"):
        (repo / d).mkdir(parents=True)
    (repo / "src" / "keep.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "web" / "old.ts").write_text("export const a = 1;\n", encoding="utf-8")
    _git(repo, "init")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.com")
    return repo, _commit(repo, "init")


def test_detect_git_changes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, base = _init_repo(tmp_path)
    monkeypatch.chdir(repo)
    assert detect(base, base) == ALL
    # Triple-dot with divergent base + add: only feature commit counts.
    (repo / "web" / "new.ts").write_text("export const b = 2;\n", encoding="utf-8")
    head_add = _commit(repo, "add web")
    _git(repo, "checkout", "--detach", base)
    (repo / "infra").mkdir()
    (repo / "infra" / "div.tf").write_text("# divergent\n", encoding="utf-8")
    assert detect(_commit(repo, "diverge"), head_add) == WEB
    # Delete.
    _git(repo, "checkout", "--detach", base)
    (repo / "src" / "keep.py").unlink()
    assert detect(base, _commit(repo, "delete src")) == PY_INFRA
    # Mixed (src + web -> all).
    _git(repo, "checkout", "--detach", base)
    (repo / "src" / "keep.py").write_text("x = 2\n", encoding="utf-8")
    (repo / "web" / "mixed.ts").write_text("export const c = 3;\n", encoding="utf-8")
    assert detect(base, _commit(repo, "mixed src and web")) == ALL
    # Cross-directory rename (web -> docs) must count both old and new paths.
    _git(repo, "checkout", "--detach", base)
    (repo / "docs").mkdir()
    _git(repo, "mv", "web/old.ts", "docs/moved.md")
    assert detect(base, _commit(repo, "rename")) == WEB
    # Non-ASCII, space, and newline filename even with core.quotepath=true.
    _git(repo, "checkout", "--detach", base)
    _git(repo, "config", "core.quotepath", "true")
    (repo / "web" / "café name\nfile.ts").write_text("export {};\n", encoding="utf-8")
    assert detect(base, _commit(repo, "weird name")) == WEB


def test_detect_git_error_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, _ = _init_repo(tmp_path)
    monkeypatch.chdir(repo)
    assert detect("missing-base", "missing-head") == ALL


_CI_YML = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "ci.yml"
_WORKFLOW = yaml.load(_CI_YML.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
_GATE_STEP = _WORKFLOW["jobs"]["gate"]["steps"][0]
_GATE_RUN = _GATE_STEP["run"]
_GATE_OK = {
    "PLAN_RESULT": "success",
    "SUBMISSION_RESULT": "success",
    "CHECK_RESULT": "success",
    "INFRA_RESULT": "success",
    "WEB_RESULT": "success",
    "NEED_PYTHON": "true",
    "NEED_INFRA": "true",
    "NEED_WEB": "true",
}
_SKIP_PY_INFRA = {
    "NEED_PYTHON": "false",
    "NEED_INFRA": "false",
    "CHECK_RESULT": "skipped",
    "INFRA_RESULT": "skipped",
}


@pytest.mark.parametrize(
    ("overrides", "ok"),
    [
        ({}, True),
        (_SKIP_PY_INFRA, True),
        ({**_SKIP_PY_INFRA, "NEED_WEB": "false", "WEB_RESULT": "skipped"}, True),
        ({"PLAN_RESULT": "failure"}, False),
        ({"SUBMISSION_RESULT": "failure"}, False),
        ({"CHECK_RESULT": "failure"}, False),
        ({"INFRA_RESULT": "failure"}, False),
        ({"WEB_RESULT": "cancelled"}, False),
        ({"CHECK_RESULT": "skipped"}, False),
        ({"INFRA_RESULT": "skipped"}, False),
        ({"WEB_RESULT": "skipped"}, False),
        ({"NEED_PYTHON": ""}, False),
        ({"NEED_INFRA": ""}, False),
        ({"NEED_WEB": ""}, False),
    ],
)
def test_ci_gate(overrides: dict[str, str], ok: bool) -> None:
    proc = subprocess.run(
        ["bash", "-c", _GATE_RUN],
        env={**_GATE_OK, **overrides},
        capture_output=True,
        check=False,
    )
    assert (proc.returncode == 0) is ok


def test_ci_workflow_contract() -> None:
    pr_types = _WORKFLOW["on"]["pull_request"]["types"]
    assert len(pr_types) == 4
    assert set(pr_types) == {"opened", "synchronize", "reopened", "edited"}
    gate = _WORKFLOW["jobs"]["gate"]
    assert "always()" in gate["if"]
    assert len(gate["needs"]) == 5
    assert set(gate["needs"]) == {"plan", "submission", "check", "infra", "web"}
    assert "github.event_name == 'workflow_dispatch' && 'Manual CI Gate'" in gate["name"]
    assert "'CI Gate'" in gate["name"]
    assert "'Branch Submission Gate'" in gate["name"]


@pytest.mark.parametrize("script", ("ci_checks.py", "check_submission.py"))
def test_runner_scripts_parse_on_py312(script: str) -> None:
    path = Path(__file__).resolve().parent.parent / "scripts" / script
    ast.parse(path.read_text(encoding="utf-8"), filename=str(path), feature_version=(3, 12))
