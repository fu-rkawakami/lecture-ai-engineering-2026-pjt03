"""Only fictional course rows. No network, course files or model required."""

import importlib.util
import json
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "course_catalog", Path(__file__).resolve().parents[1] / "scripts/course_catalog.py"
)
course = importlib.util.module_from_spec(spec)
spec.loader.exec_module(course)


def layout():
    rows = [f"第 {i} 回   架空テーマ{i}    用語{i}" for i in range(1, 14)]
    rows[0] += "、\n                     補足"
    rows[9] = "第 10 回   長い題・    用語10\n         続き"
    return "\n".join(rows)


def test_extract_multiline_rows_and_reject_changed_vocabulary(monkeypatch):
    rows = json.loads(course.parse_table(layout()))
    assert len(rows) == 13
    assert rows["1"] == "架空テーマ1｜用語1、補足"
    assert rows["10"] == "長い題・続き｜用語10"
    monkeypatch.setattr(course.subprocess, "check_output", lambda cmd: layout().encode())
    with pytest.raises(ValueError, match="version"):
        course.assigned_catalog(Path(__file__))


@pytest.mark.parametrize("invalid", [layout() + "\n" + layout(), layout().split("第 13 回")[0]])
def test_reject_duplicate_or_missing_lectures(invalid):
    with pytest.raises(ValueError):
        course.parse_table(invalid)


def test_private_zip_cannot_land_in_repository(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "build", Path(__file__).resolve().parents[1] / "scripts/build_editorial_check.py"
    )
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    repo = tmp_path / "repository"
    repo.mkdir()
    monkeypatch.setattr(builder, "ROOT", repo)
    sources = {"config/lectures.json": b"fictional"}
    with pytest.raises(ValueError, match="outside"):
        builder.build(tmp_path, repo / "private.zip", sources=sources, packages=())
    dest = tmp_path / "private.zip"
    builder.build(tmp_path, dest, sources=sources, packages=())
    assert dest.stat().st_mode & 0o777 == 0o600
