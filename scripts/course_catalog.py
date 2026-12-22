"""Extract the assigned vocabulary at build time. Never distribute the appendix."""

import hashlib
import json
import re
import subprocess
import unicodedata
from pathlib import Path

# Digest of the reviewed v1.0 table only. A revised appendix needs a new review.
APPENDIX_SHA256 = "a2c0d4018b2eda49d388ce00a2407cddcc5a3971c784fd57b04a1a694b797649"


def parse_table(layout: str) -> bytes:
    rows = {}
    last = None
    for line in unicodedata.normalize("NFKC", layout).splitlines():
        match = re.fullmatch(r"\s*第\s*(\d+)\s*回\s+(.+?)\s{2,}(.+)", line.rstrip())
        if match:
            number, title, words = match.groups()
            if number in rows:
                raise ValueError("Duplicate lecture")
            last = rows[number] = [title, words]
        elif last and line.strip() and len(line) - len(line.lstrip()) >= 5:
            title, words = last
            if words.endswith("、"):
                last[1] += line.strip()
            elif title.endswith("・"):
                last[0] += line.strip()
    if list(rows) != [str(i) for i in range(1, 14)]:
        raise ValueError("Expected lectures 1 through 13 in order")
    catalog = {k: f"{title}｜{words}" for k, (title, words) in rows.items()}
    return json.dumps(catalog, ensure_ascii=False, indent=2).encode() + b"\n"


def assigned_catalog(pdf: Path) -> bytes:
    layout = subprocess.check_output(
        [
            "pdftotext",
            "-layout",
            "-enc",
            "UTF-8",
            "-f",
            "10",
            "-l",
            "11",
            str(pdf.resolve(strict=True)),
            "-",
        ],
    ).decode()
    data = parse_table(layout)
    if hashlib.sha256(data).hexdigest() != APPENDIX_SHA256:
        raise ValueError("Check the assigned appendix version and PDF layout")
    return data
