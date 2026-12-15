"""Verify both offline grading sheets using only the public synthetic news fixture."""

import json
from contextlib import redirect_stdout
from datetime import datetime
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import grade_pilot
from playwright.sync_api import expect, sync_playwright

from pjt03.common.clock import JST
from pjt03.common.config import digest, encoded
from pjt03.editorial import paper_pilot as pilot
from pjt03.editorial.selection import ROOT, TOPIC_HASH


def fixture(folder):
    sample = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_text())[0]
    batch = [
        dict(
            id=f"2001.000{i:02d}v1",
            title=sample["title"],
            abstract=" ".join(sample["facts"]),
            published="2020-01-01T00:00:00Z",
            updated="2026-12-13T09:00:00Z",
            category="cs.CL",
        )
        for i in range(pilot.PAPERS)
    ]
    manifest = digest(encoded(batch))
    policy = dict(
        manifest=manifest, purpose=pilot.PURPOSE, policy=pilot.POLICY, topic_hash=TOPIC_HASH
    )

    def replay(event, stage, **fields):
        response = sample["responses"][stage]
        return dict(response, reference=fields["reference"]) if stage == "check" else response

    rows = pilot.run(
        pilot.load_batch(batch, manifest),
        digest(encoded(policy)),
        datetime(2026, 12, 14, tzinfo=JST),
        replay,
    )
    assert sum(row["status"] == "DRAFT" for row in rows) == pilot.DRAFTS
    (folder / "batch.json").write_bytes(encoded(batch))
    (folder / "report.json").write_bytes(encoded(dict(result="FINISHED", policy=policy, rows=rows)))
    return sample


def cli(folder, *args, reject=False):
    command = ["grade_pilot", "--papers", folder / "batch.json", "--report", folder / "report.json"]
    with patch("sys.argv", list(map(str, [*command, *args]))), redirect_stdout(StringIO()) as out:
        try:
            grade_pilot.main()
        except SystemExit as exc:
            assert reject and exc.code == "PILOT_GRADE_UNAVAILABLE"
        else:
            assert not reject
        return out.getvalue()


def download(page, button, folder):
    with page.expect_download() as result:
        page.locator(button).click()
    path = folder / result.value.suggested_filename
    result.value.save_as(path)
    return path


def invalid_imports(page, path):
    data = json.loads(path.read_bytes())
    rows = data["rows"]
    first, last = list(rows)[0], list(rows)[-1]
    changed = {**rows, first: dict(rows[first], reason="置換してはいけない")}
    for wrong in [
        dict(data, version="stale"),
        dict(data, phase="accuracy"),
        dict(data, format="other"),
        dict(data, rows={first: rows[first]}),
        dict(data, rows={**rows, "unknown": rows[first]}),
        *[
            dict(data, rows={**changed, last: dict(rows[last], **bad)})
            for bad in [
                dict(primary="14"),
                dict(primary=False),
                dict(reason=5),
                dict(reason="長" * 501),
                dict(extra=""),
            ]
        ],
    ]:
        page.locator("#file").set_input_files(
            dict(name="bad.json", mimeType="application/json", buffer=encoded(wrong))
        )
        expect(page.locator("#open")).to_be_enabled()
        expect(page.locator("#notice")).to_contain_text("読み込めません")
        expect(page.locator("textarea").first).to_have_value("入力中")


def verify(browser, folder):
    sample = fixture(folder)
    first, second = folder / "lectures.html", folder / "accuracy.html"
    cli(folder, "--sheet", first)
    assert sample["responses"]["article"]["summary"] not in first.read_text()
    assert sample["responses"]["select"]["reason"] not in first.read_text()
    page = browser.new_page(viewport={"width": 320, "height": 760}, offline=True)
    page.set_default_timeout(4000)
    errors = []
    page.on("pageerror", lambda exc: errors.append(type(exc).__name__))
    page.on(
        "request",
        lambda req: errors.append("external") if not req.url.startswith("file:") else None,
    )
    page.goto(first.as_uri())
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    forms = page.locator("article")
    expect(forms).to_have_count(10)
    reason = page.locator("textarea").first
    page.locator("select").first.select_option("0")
    reason.fill("  ")
    expect(page.locator("#count")).to_have_text("0 / 10 件完了")
    reason.fill("文1・2")
    forms.nth(1).locator("textarea").fill("途中")
    expect(page.locator("#finish")).to_be_disabled()
    assert page.evaluate("localStorage.length + sessionStorage.length") == 0
    progress = download(page, "#save", folder)
    assert sample["title"] not in progress.read_text()
    cli(folder, "--lectures", progress, "--sheet", second, reject=True)
    assert not second.exists()
    page.reload()
    expect(reason).to_have_value("")
    reason.fill("入力中")
    invalid_imports(page, progress)
    page.once("dialog", lambda dialog: dialog.dismiss())
    page.locator("#file").set_input_files(progress)
    expect(page.locator("#open")).to_be_enabled()
    expect(reason).to_have_value("入力中")
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator("#file").set_input_files(progress)
    expect(page.locator("#count")).to_have_text("1 / 10 件完了")
    expect(reason).to_have_value("文1・2")
    expect(forms.nth(1).locator("textarea")).to_have_value("途中")
    page.locator("#next").click()
    expect(forms.nth(1)).to_be_focused()
    for card in forms.all()[1:]:
        card.locator("select").select_option("4")
        card.locator("textarea").fill("文1・2")
    complete_progress = download(page, "#save", folder)
    cli(folder, "--lectures", complete_progress, "--sheet", second, reject=True)
    assert not second.exists()
    page.locator("#next").click()
    expect(page.locator("#finish")).to_be_focused()
    labels = download(page, "#finish", folder)
    assert labels.name == "pilot-lectures.private.json"
    cli(folder, "--lectures", labels, "--sheet", second)
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(second.as_uri())
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    expect(forms).to_have_count(3)
    page.locator("#file").set_input_files(progress)
    expect(page.locator("#notice")).to_contain_text("読み込めません")
    for card in forms.all():
        card.locator("[name=summary]").select_option("supported")
        card.locator("textarea").fill("文1・2")
    expect(page.locator("#finish")).to_be_disabled()
    progress = download(page, "#save", folder)
    cli(folder, "--answers", labels, progress, reject=True)
    page.reload()
    page.locator("#file").set_input_files(progress)
    expect(page.locator("#notice")).to_contain_text("読み込みました")
    for card, choice in zip(forms.all(), ("supported", "error", "uncertain"), strict=True):
        card.locator("[name=explanation]").select_option(choice)
    accuracy = download(page, "#finish", folder)
    assert accuracy.name == "pilot-accuracy.private.json"
    human = json.loads(cli(folder, "--answers", labels, accuracy))["human"]
    assert human["correct_drafts"]["n"] == 1 and human["lecture"]["n"] == 9
    assert page.evaluate("localStorage.length + sessionStorage.length") == 0
    assert not errors
    page.close()
    print("PASS: offline grading, resume, invalid files, stage gates and CLI scoring")


if __name__ == "__main__":
    with TemporaryDirectory() as directory, sync_playwright() as p:
        browser = p.chromium.launch(
            channel="chrome",
            headless=True,
            args=["--disable-background-networking", "--disable-sync", "--no-first-run"],
        )
        try:
            verify(browser, Path(directory))
        finally:
            browser.close()
