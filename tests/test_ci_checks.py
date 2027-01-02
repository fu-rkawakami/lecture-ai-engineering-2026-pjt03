import ast
import runpy
import subprocess
from pathlib import Path

import pytest
import yaml

_MOD = runpy.run_path(str(Path(__file__).resolve().parent.parent / "scripts" / "ci_checks.py"))
plan, detect = _MOD["plan"], _MOD["detect"]
parse_shard, shard_tests, ci_main = _MOD["parse_shard"], _MOD["shard_tests"], _MOD["main"]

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
    check = _WORKFLOW["jobs"]["check"]
    assert check["strategy"]["fail-fast"] == "false"
    assert check["strategy"]["matrix"]["shard"] == ["1", "2", "3", "4"]
    check_runs = "\n".join(step.get("run", "") for step in check["steps"])
    assert "make lint" in check_runs
    assert "make demo" in check_runs
    assert "make test-local-shard" in check_runs
    gate = _WORKFLOW["jobs"]["gate"]
    assert "always()" in gate["if"]
    assert len(gate["needs"]) == 5
    assert set(gate["needs"]) == {"plan", "submission", "check", "infra", "web"}
    assert "github.event_name == 'workflow_dispatch' && 'Manual CI Gate'" in gate["name"]
    assert "'CI Gate'" in gate["name"]
    assert "'Branch Submission Gate'" in gate["name"]


@pytest.mark.parametrize(
    ("spec", "expected"),
    [("1/4", (1, 4)), ("4/4", (4, 4)), ("1/1", (1, 1))],
)
def test_parse_shard_valid(spec: str, expected: tuple[int, int]) -> None:
    assert parse_shard(spec) == expected


@pytest.mark.parametrize(
    "bad",
    ["", "0/4", "5/4", "1/0", "1", "1/2/3", " 1/4", "1/4 ", "a/4", "-1/4", "１/4"],
)
def test_parse_shard_rejects_invalid(bad: str) -> None:
    with pytest.raises(ValueError):
        parse_shard(bad)


def test_shard_tests_partitions_real_tests_completely_and_disjointly() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    tests_dir = repo_root / "tests"
    shards = [shard_tests(tests_dir, idx, 4) for idx in range(1, 5)]
    assert all(len(s) > 0 for s in shards)
    flat = [item for s in shards for item in s]
    assert len(flat) == len(set(flat))

    expected = sorted(
        p.relative_to(repo_root).as_posix()
        for p in tests_dir.rglob("*.py")
        if p.is_file()
        and not any(
            part == "__pycache__" or part.startswith(".") for part in p.relative_to(tests_dir).parts
        )
        and (p.name.startswith("test_") or p.name.endswith("_test.py"))
    )
    assert sorted(flat) == expected


def test_shard_tests_works_inside_hidden_parent_dir_and_ignores_helpers(tmp_path: Path) -> None:
    repo = tmp_path / ".worktree" / "repo"
    tests_dir = repo / "tests"
    (tests_dir / "nested").mkdir(parents=True)
    (tests_dir / ".hidden").mkdir()
    (tests_dir / "__pycache__").mkdir()

    (tests_dir / "test_big.py").write_text("x = 1\n" * 100, encoding="utf-8")
    (tests_dir / "test_small.py").write_text("x = 1\n", encoding="utf-8")
    (tests_dir / "nested" / "extra_test.py").write_text("x = 1\n" * 20, encoding="utf-8")
    (tests_dir / "conftest.py").write_text("", encoding="utf-8")
    (tests_dir / "helper.py").write_text("", encoding="utf-8")
    (tests_dir / ".hidden" / "test_skip.py").write_text("", encoding="utf-8")
    (tests_dir / "__pycache__" / "test_skip.py").write_text("", encoding="utf-8")

    s1 = shard_tests(tests_dir, 1, 2)
    s2 = shard_tests(tests_dir, 2, 2)
    assert sorted(s1 + s2) == [
        "tests/nested/extra_test.py",
        "tests/test_big.py",
        "tests/test_small.py",
    ]
    assert set(s1).isdisjoint(set(s2))
    assert "tests/test_big.py" in s1
    with pytest.raises(ValueError, match="no assigned test files"):
        shard_tests(tests_dir, 4, 4)


def test_exec_shard_runs_selected_files_and_rejects_bad_args(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_a.py").write_text("a = 1\n", encoding="utf-8")
    (tests_dir / "test_b.py").write_text("b = 1\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    seen: list[list[str]] = []

    def fake_run(cmd: list[str], *, check: bool = False) -> subprocess.CompletedProcess[str]:
        assert check is False
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert ci_main(["--exec-shard", "1/2", "--", "-m", "pytest", "-q"]) == 0
    assert len(seen) == 1
    assert seen[0][1:5] == ["-m", "pytest", "-q", "tests/test_a.py"]
    assert ci_main(["--exec-shard", "0/2", "--", "-m", "pytest"]) == 2
    assert ci_main(["--unknown"]) == 2


@pytest.mark.parametrize("script", ("ci_checks.py", "check_submission.py"))
def test_runner_scripts_parse_on_py312(script: str) -> None:
    path = Path(__file__).resolve().parent.parent / "scripts" / script
    ast.parse(path.read_text(encoding="utf-8"), filename=str(path), feature_version=(3, 12))
