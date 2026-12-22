"""Offline CLI. Never log an article, response, label, or private path."""

import json
import os
import sys
from pathlib import Path

from pjt03.common.config import digest, encoded
from pjt03.evaluation import require, seal
from pjt03.evaluation.metrics import (
    accuracy,
    artificial,
    engagement,
    lecture_match,
    lecture_sets,
    operations,
    recommendation,
    trial,
    work,
)
from pjt03.evaluation.products import product_manifest
from pjt03.evaluation.regression import cap_report, inventory, separation_check
from pjt03.evaluation.sampling import comparison, sample_order, split

METRICS = dict(
    trial=trial,
    accuracy=accuracy,
    artificial=artificial,
    operations=operations,
    work=work,
    engagement=engagement,
    lecture_match=lecture_match,
    lecture_sets=lecture_sets,
    recommendation=recommendation,
)


def report(data):
    require(data["mode"] in ("synthetic", "measurement"))
    sections = data.keys() - {"mode"}
    require(sections and sections <= METRICS.keys())
    return seal(
        dict(
            kind="report",
            mode=data["mode"],
            input_hash=digest(encoded(data)),
            metrics={k: fn(data[k]) for k, fn in METRICS.items() if k in sections},
        )
    )


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def reject(value):
    raise ValueError


def main(args):
    if args == ["demo"]:
        from pjt03.evaluation.demo import records

        print(json.dumps(report(records()), ensure_ascii=False, indent=2))
        return 0
    commands = dict(
        compare=comparison,
        order=sample_order,
        split=split,
        products=product_manifest,
        report=report,
        regression=inventory,
        caps=cap_report,
        separate=separation_check,
    )
    if len(args) != 3 or args[0] not in commands:
        print(
            "usage: python -m pjt03.evaluation demo | {"
            + ",".join(commands)
            + "} INPUT.json OUTPUT.json",
            file=sys.stderr,
        )
        return 2
    try:
        action, src, dst = args
        root = Path(__file__).resolve().parents[3]
        source = Path(src).resolve(strict=True)
        output = Path(dst)
        require(source.is_file() and not source.is_relative_to(root))
        require(not output.resolve().is_relative_to(root) and not output.is_symlink())
        data = json.loads(source.read_bytes(), object_pairs_hook=unique, parse_constant=reject)
        result = commands[action](data)
        payload = encoded(result) + b"\n"
        with open(output, "xb", opener=lambda name, flags: os.open(name, flags, 0o600)) as f:
            f.write(payload)
    except Exception:
        print("評価入力、版、または非公開ファイルの保存先を確認してください。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
