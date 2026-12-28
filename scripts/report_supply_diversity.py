"""Offline CLI for #37 supply-diversity reporting. No AWS or network access."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from pjt03.daily.supply_report import SupplyReportError, build_report, render_markdown


def _load_json(path: Path) -> object:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        raise SupplyReportError("FILE_ERROR") from None
    try:
        return json.loads(raw)
    except ValueError:
        raise SupplyReportError("INVALID_JSON") from None


def _is_same_path(src: Path, dst: Path) -> bool:
    try:
        if src.resolve() == dst.resolve():
            return True
        if dst.exists() and src.exists() and os.path.samefile(src, dst):
            return True
    except OSError:
        return False
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate sanitized supply-diversity report.")
    parser.add_argument("--input", required=True, help="Local JSON snapshot path")
    parser.add_argument("--format", choices=("json", "markdown", "both"), default="json")
    parser.add_argument("--output", help="Optional output file path")
    args = parser.parse_args(argv)
    try:
        in_path = Path(args.input)
        out_path = Path(args.output) if args.output else None
        if out_path is not None and _is_same_path(in_path, out_path):
            raise SupplyReportError("SAME_INPUT_OUTPUT")
        payload = _load_json(in_path)
        report = build_report(payload)
        if args.format == "json":
            rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        elif args.format == "markdown":
            rendered = render_markdown(report)
        else:
            rendered = (
                json.dumps(report, ensure_ascii=False, indent=2) + "\n\n" + render_markdown(report)
            )
        if out_path is not None:
            try:
                out_path.write_text(rendered, encoding="utf-8")
            except OSError:
                raise SupplyReportError("FILE_ERROR") from None
        else:
            sys.stdout.write(rendered)
    except SupplyReportError as exc:
        sys.stderr.write(f"ERROR:{exc.code}\n")
        return 1
    except Exception:
        sys.stderr.write("ERROR:INTERNAL_ERROR\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
