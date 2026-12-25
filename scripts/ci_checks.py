"""Determine which CI suites must run for changed paths."""

import os
import subprocess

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
        if path.startswith(("src/", "tests/")):
            needed["python"] = True
            continue
        if path.startswith("infra/"):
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


def main() -> int:
    """Print GitHub Actions output lines for BASE_SHA and HEAD_SHA."""
    result = detect(os.environ.get("BASE_SHA", ""), os.environ.get("HEAD_SHA", ""))
    for key in KEYS:
        value = "true" if result[key] else "false"
        print(f"{key}={value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
