"""M-8/M-9 preflight. Never print paths, file contents or matched secrets."""

import re
import subprocess

badfile = re.compile(
    rb"(^|/)(?:AGENTS\.override\.md$|[^/]+\.private\.json$|[^/]+-blind\.html$|arxiv-dev-[^/]+\.json$|\.env(?:$|\.(?!example$))|[^/]+\.local\.json$|[^/]*\.tfstate(?:$|\.)|id_ed25519$|id_rsa$|[^/]+\.(key|pem|p12|db|sqlite[^/]*|tfvars|tfplan)$|credentials$|pjt03-private/|node_modules/|\.aws/|\.venv/)"
)
tokens = re.compile(
    rb"(?:\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{40,}|\bAIza[A-Za-z0-9_-]{35}\b|(?:xox[a-z]-[A-Za-z0-9_-]{20,})|hooks\.slack\.com/services/[A-Za-z0-9]{8,}/[A-Za-z0-9]{8,}/[A-Za-z0-9]{18,}|----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----|(?:gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{76,})|\bAQ\.[A-Za-z0-9_-]{55,})"
)


def git(*args):
    return subprocess.check_output(["git", *args])


def readme_gaps(data):
    heading = re.search(r"^## 最終課題での取り組み[ \t]*$", data, re.MULTILINE)
    section = data[heading.end() :].split("\n## ", 1)[0] if heading else ""
    gaps = [
        word
        for word in (
            "デモを試す",
            "実装と検証の範囲",
            "定期実行の設定",
            "情報源・ライセンスと利用条件",
        )
        if word not in section
    ]
    # M-9 specifies the section title, but item 5 describes the content.
    if not re.search(r"^### (?:工夫した|特に評価してほしい)ポイント[ \t]*$", section, re.MULTILINE):
        gaps.append("工夫したポイント")
    return gaps


def audit():
    if git("ls-files", "-u") or git("rev-parse", "--is-shallow-repository").strip() != b"false":
        raise SystemExit("Full history and resolved index required")
    records = git("ls-files", "--stage", "-z").split(b"\0")
    objects = set()
    paths = set()
    for record in filter(None, records):
        meta, path = record.split(b"\t", 1)
        objects.add(meta.split()[1])
        paths.add(path)
    for record in git("rev-list", "--objects", "HEAD").splitlines():
        objects.add(record.split(b" ", 1)[0])
    paths.update(
        git("log", "--format=", "--name-only", "-z", "--full-history", "-m", "HEAD").split(b"\0")
    )
    risky = sum(bool(badfile.search(p) or tokens.search(p)) for p in paths if p)
    # Stream each object so memory usage does not grow with total history size.
    found = blobs = 0
    with subprocess.Popen(
        ["git", "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as proc:
        for oid in sorted(objects):
            proc.stdin.write(oid + b"\n")
            proc.stdin.flush()
            _, kind, size = proc.stdout.readline().split()
            value = proc.stdout.read(int(size))
            if proc.stdout.read(1) != b"\n":
                raise SystemExit("Incomplete object")
            if kind in (b"blob", b"commit"):
                blobs += kind == b"blob"
                found += bool(tokens.search(value))
        proc.stdin.close()
        if proc.wait():
            raise SystemExit("Incomplete history")
    gaps = readme_gaps(git("show", ":README.md").decode())
    print(f"M-8  blobs={blobs}  suspicious_paths={risky}  secret_patterns={found}")
    print("M-9  missing sections", gaps)
    return int(bool(found or risky or gaps))


if __name__ == "__main__":
    raise SystemExit(audit())
