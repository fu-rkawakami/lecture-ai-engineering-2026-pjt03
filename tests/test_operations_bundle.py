"""Exercise the actual owner ZIP with a fictional catalog, never a course document."""

from datetime import date
from zipfile import ZipFile

from pjt03.editorial import paper_pilot as pilot


def test_operations_zip_includes_runtime_instructions(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(pilot.ROOT / "scripts"))
    import build_journal
    import course_catalog

    monkeypatch.setattr(course_catalog, "assigned_catalog", lambda _: b"{}")
    web = tmp_path / "web"
    static = web / "_next/static"
    static.mkdir(parents=True)
    (static / "mock.js").write_bytes(b"/owner.json")
    (web / "index.html").write_bytes(b'<meta name="pjt03-operations" content="1">')
    for name in ["newsreader-OFL.txt", "icon.svg"]:
        (web / name).touch()
    deps = tmp_path / "deps"
    deps.mkdir()
    for package in (
        "attr attrs defusedxml jsonschema jsonschema_specifications referencing rpds yaml"
    ).split():
        (deps / package).mkdir()
    out = tmp_path / "journal.zip"
    build_journal.bundle(deps, out, web, operations=True, order_pdf=tmp_path / "dummy.pdf")
    with ZipFile(out) as archive:
        paths = {p for p in archive.namelist() if p.startswith("prompts/")}
        assert {"prompts/record-article.txt", "prompts/record-brief.txt"} <= paths
        assert {"prompts/bulletin-article.txt", "prompts/bulletin-basis.txt"} <= paths
        assert {
            "prompts/bulletin-detail.txt",
            "prompts/release-grounding-detail.txt",
            "prompts/daily-check-detail.txt",
            "prompts/daily-article-detail.txt",
            "prompts/release-check-detail.txt",
        } <= paths
        assert "prompts/number-check.txt" in paths
        assert "config/mechanisms.json" in archive.namelist()
        assert "src/pjt03/editorial/mechanisms.py" in archive.namelist()
        assert {
            f"prompts/mechanism-{name}.txt" for name in ("article", "check", "revision")
        } <= paths
        assert "src/pjt03/editorial/numeric_notation.py" in archive.namelist()
        assert "src/pjt03/editorial/token_rates.py" in archive.namelist()
        assert "prompts/bulletin-judge.txt" not in paths
        assert not any("probe-" in p or "fixtures/" in p for p in archive.namelist())
        for path in paths:
            assert archive.read(path) == (pilot.ROOT / path).read_bytes()
            archive.extract(path, tmp_path)
    monkeypatch.setattr(pilot, "ROOT", tmp_path)
    for day in (17, 23, 24):
        for release, secondary in [(False, False), (True, False), (True, True)]:
            for stage in pilot.DAILY_LIMITS:
                assert pilot.instruction(
                    stage,
                    daily=True,
                    edition=date(2026, 12, day),
                    early=True,
                    release=release,
                    secondary=secondary,
                )
