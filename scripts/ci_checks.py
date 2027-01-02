"""Determine which CI suites must run for changed paths and shard pytest files."""

import os
import subprocess
import sys
from pathlib import Path

KEYS = ("python", "infra", "web")


def _all_checks() -> dict[str, bool]:
    return {"python": True, "infra": True, "web": True}


def _is_valid_path(path: str) -> bool:
    if not isinstance(path, str) or not path:
        return False
    if path.startswith("/") or "\\" in path or "\x00" in path:
        return False
    parts = path.split("/")
    return not any(part in {"", ".", ".."} for part in parts)


def _is_valid_ref(ref: str) -> bool:
    if not isinstance(ref, str) or not ref:
        return False
    if ref.startswith("-") or ".." in ref:
        return False
    return not any(ch.isspace() or ch == "\x00" for ch in ref)


def plan(paths: list[str]) -> dict[str, bool]:
    """Return required CI suites for repo-relative changed paths."""
    items = list(paths)
    if not items:
        return _all_checks()

    needed = {"python": False, "infra": False, "web": False}
    for path in items:
        if not _is_valid_path(path):
            return _all_checks()
        if path == "docs/requirements.md":
            needed["python"] = True
            continue
        if path == "README.md" or path.startswith("docs/"):
            continue
        if path == "web/src/generated" or path.startswith("web/src/generated/"):
            return _all_checks()
        if path.startswith("web/"):
            needed["web"] = True
            continue
        if path.startswith("tests/"):
            needed["python"] = True
            continue
        if path.startswith(("src/", "infra/")):
            needed["python"] = True
            needed["infra"] = True
            continue
        return _all_checks()
    return needed


def detect(base: str, head: str) -> dict[str, bool]:
    """Diff BASE...HEAD via git and return required CI suites (fail closed)."""
    if not _is_valid_ref(base) or not _is_valid_ref(head):
        return _all_checks()

    cmd = [
        "git",
        "diff",
        "--no-renames",
        "--name-only",
        "-z",
        f"{base}...{head}",
        "--",
    ]
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
        )
    except OSError:
        return _all_checks()

    if proc.returncode != 0:
        return _all_checks()

    raw = proc.stdout
    if not raw:
        return _all_checks()
    if raw.endswith(b"\x00"):
        raw = raw[:-1]

    try:
        paths = [entry.decode("utf-8") for entry in raw.split(b"\x00")]
    except UnicodeDecodeError:
        return _all_checks()
    return plan(paths)


def parse_shard(spec: str) -> tuple[int, int]:
    """Parse strict '<shard>/<total>' (1-indexed) specification."""
    if not isinstance(spec, str):
        raise ValueError("Shard specification must be a string")
    parts = spec.split("/")
    if len(parts) != 2 or not all(part.isascii() and part.isdigit() for part in parts):
        raise ValueError(f"Invalid shard specification: {spec!r}")
    shard, total = int(parts[0]), int(parts[1])
    if total < 1 or shard < 1 or shard > total:
        raise ValueError(f"Shard out of range: {spec!r}")
    return shard, total


def shard_tests(tests_dir: Path, shard: int, total: int) -> list[str]:
    """Deterministically partition pytest files in tests_dir into `total` balanced shards."""
    if total < 1 or shard < 1 or shard > total:
        raise ValueError(f"Shard out of range: {shard}/{total}")
    if not tests_dir.is_dir():
        raise ValueError(f"Tests directory not found: {tests_dir}")

    base = tests_dir.parent
    candidates: list[tuple[int, str]] = []
    for path in tests_dir.rglob("*.py"):
        if not path.is_file():
            continue
        inner_parts = path.relative_to(tests_dir).parts
        if any(part == "__pycache__" or part.startswith(".") for part in inner_parts):
            continue
        if not (path.name.startswith("test_") or path.name.endswith("_test.py")):
            continue
        rel = path.relative_to(base).as_posix()
        if not _is_valid_path(rel):
            raise ValueError(f"Unsafe test path: {rel!r}")
        candidates.append((path.stat().st_size, rel))

    if not candidates:
        raise ValueError(f"No pytest files found under {tests_dir}")

    candidates.sort(key=lambda item: (-item[0], item[1]))
    loads = [0] * total
    buckets: list[list[str]] = [[] for _ in range(total)]
    for size, rel in candidates:
        target = min(range(total), key=lambda idx: (loads[idx], len(buckets[idx]), idx))
        buckets[target].append(rel)
        loads[target] += size

    selected = sorted(buckets[shard - 1])
    if not selected:
        raise ValueError(f"Shard {shard}/{total} has no assigned test files")
    return selected


def main(argv: list[str] | None = None) -> int:
    """Print GitHub Actions output lines or execute one pytest shard."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        result = detect(os.environ.get("BASE_SHA", ""), os.environ.get("HEAD_SHA", ""))
        for key in KEYS:
            value = "true" if result[key] else "false"
            print(f"{key}={value}")
        return 0

    if len(args) >= 4 and args[0] == "--exec-shard" and args[2] == "--":
        try:
            shard, total = parse_shard(args[1])
            files = shard_tests(Path("tests"), shard, total)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        proc = subprocess.run([sys.executable, *args[3:], *files], check=False)
        return proc.returncode

    print(f"Unsupported arguments: {args!r}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
