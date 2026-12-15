"""Replay the archived development pilot in a disposable Desk. Never enable delivery."""

import argparse
import json
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from time import perf_counter

from moto import mock_aws
from playwright.sync_api import expect
from verify_daily_reader import choose, local_page, with_browser

from pjt03.common.clock import JST, FixtureClock, millis
from pjt03.common.config import Hold
from pjt03.daily.demo import demo_store
from pjt03.daily.desk import Desk, minute
from pjt03.daily.policy import Permit
from pjt03.daily.web_check import verify
from pjt03.editorial.saved_papers import check_draft, checked_rows
from pjt03.editorial.selection import select
from pjt03.reader.drafts import DraftShelf


def replay(batch, report):
    # DraftShelf checks that both paths are external, the complete manifest matches,
    # and that a FINISHED report still belongs to the pre-observation pilot.
    shelf = DraftShelf(batch, report)
    data = json.loads(report.read_bytes())
    pairs = checked_rows(json.loads(batch.read_bytes()), data)
    stats = Counter(inputs=len(pairs))
    drafts = []
    for event, row in pairs:
        stats[row["status"]] += 1
        if "selection" in row:
            selected = select(event, row["selection"])
            stats["selected"] += int(selected.included)
            stats["classified"] += 1
        if row["status"] != "DRAFT" or "question" not in row:
            continue
        paper = check_draft(event, row, data["policy"])
        stats["claims_rechecked"] += len(row["proof"]["claims"])
        stats["quizzes_rechecked"] += 1
        story = event.lead
        date = datetime.fromtimestamp(story.published_at / 1000, JST).date()
        # Use the original publication time. Do not re-date an old paper as today's news.
        day = date + timedelta(days=2)
        exact = replace(story, url="https://arxiv.org/abs/" + story.version)
        drafts.append((day, replace(event, stories=(exact,)), row, paper.question))
    if (
        not drafts
        or len(drafts) != len(shelf.entries)
        or len({day for day, *_ in drafts}) != len(drafts)
    ):
        raise Hold("UNSUPPORTED_ARCHIVE")

    def current():
        if not all(item.current() for item in shelf.entries):
            raise Hold("ARCHIVE_CHANGED")

    current()
    return sorted(drafts, key=lambda draft: draft[0]), stats, current


def exercise(browser, origin, admin_origin, password, desk, drafts, stats, current):
    operator = local_page(
        browser,
        admin_origin,
        "/admin",
        http_credentials={"username": "admin", "password": password, "origin": admin_origin},
    )
    page = local_page(browser, origin, viewport={"width": 390, "height": 844})
    expect(page.locator(".result-bar")).to_contain_text("更新待ち")
    for count, (day, event, row, quiz) in enumerate(drafts, 1):
        current()
        desk.clock.at = minute(day, 6, 30)
        assert desk.enqueue(day, event, row)
        desk.store.commit(
            dict(pk="NIGHT", sk=day.isoformat(), state="DONE", grant=desk.permit.grant)
        )
        page.reload()
        expect(page.locator(".story-card")).to_have_count(count - 1)
        operator.reload()
        record = operator.locator(".review").filter(has_text=row["article"]["title"])
        record.locator(":scope > summary").click()
        expect(record.locator(".compare")).to_contain_text(event.lead.title)
        links = record.locator(".support")
        expect(links).to_have_count(len(row["proof"]["claims"]))
        for link in links.all():
            link.locator("summary").click()
            expect(link.locator("p").first).to_be_visible()
            stats["support_opened"] += 1
        record.locator("textarea").fill("隔離環境の自動操作試験・実配信不可")
        record.get_by_role("button", name="記事と設問を承認").click()
        expect(record.locator("summary .tag")).to_have_text("承認済み")
        page.reload()
        expect(page.locator(".story-card")).to_have_count(count - 1)
        current()
        desk.clock.at = minute(day, 7)
        started = perf_counter()
        issue = desk.publish()
        assert issue["ids"] == [event.event_id] and desk.publish() == issue
        assert not verify(desk, issue)
        page.reload()
        expect(page.locator(".story-card")).to_have_count(count)
        page.get_by_role("link", name=row["article"]["title"]).click()
        expect(page.locator(".quiz")).to_be_visible()
        stats["publish_to_quiz_ms"] += round((perf_counter() - started) * 1000)
        expect(page.locator(".source a")).to_have_attribute("href", event.lead.url)
        expect(page.locator(".outcome, .notes")).to_have_count(0)
        for i, values in enumerate((quiz.choices, quiz.reasons)):
            group = page.get_by_role("radiogroup").nth(i)
            group.get_by_role("radio").filter(has_text=values[quiz.answer[i]]).click()
        with page.expect_response("**/answers") as result:
            page.get_by_role("button", name="採点して解説を読む").click()
        assert result.value.ok and result.value.json()["correct"]
        expect(page.locator(".notes")).to_contain_text(row["article"]["explanation"])
        stats["graded"] += 1
        current()
        page.goto(origin)
    expect(page.locator(".story-card")).to_have_count(len(drafts))
    stats["issues"] = len(drafts)
    title = drafts[-1][2]["article"]["title"]
    page.get_by_label("記事を検索").fill(title)
    expect(page.locator(".story-card")).to_have_count(1)
    page.get_by_role("link", name=title).click()
    expect(page.locator(".quiz")).to_be_visible()
    submit = choose(page)
    link = page.url
    operator.reload()
    record = operator.locator(".review").filter(has_text=title)
    record.locator(":scope > summary").click()
    record.locator("textarea").fill("隔離環境の自動操作試験・取り下げ")
    record.get_by_role("button", name="取り下げ").click()
    expect(record.locator("summary .tag")).to_have_text("取り下げ")
    with page.expect_response("**/answers") as sent:
        submit.click()
    assert sent.value.status == 404
    expect(page.locator(".quiz, .notes, .outcome")).to_have_count(0)
    page.goto(link)
    expect(page.locator("main [role=alert]")).to_contain_text("閲覧できません")
    page.goto(origin)
    expect(page.locator(".story-card")).to_have_count(len(drafts) - 1)
    expect(page.get_by_role("link", name=title)).to_have_count(0)
    assert verify(desk, issue) == "ISSUE_CHANGED"
    stats["withdrawal_checked"] = 1


def run(batch, report):
    drafts, stats, current = replay(batch, report)
    with mock_aws():
        clock = FixtureClock(minute(drafts[0][0], 6))
        permit = Permit("demo", "development-replay", millis(minute(drafts[-1][0], 8)), frozenset())
        desk = Desk(demo_store(), clock, permit)
        with_browser(desk, lambda *args: exercise(*args, drafts, stats, current))
    return dict(mode="archived-development", simulated_approval=True, new_model_calls=0, **stats)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--papers", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.papers, args.report)))
    except Exception as error:
        # Browser assertions may contain a draft or a source. Only report a local line number.
        import traceback

        frames = traceback.extract_tb(error.__traceback__)
        line = next((f.lineno for f in reversed(frames) if f.filename == __file__), 0)
        raise SystemExit(f"REPLAY_FAILED {type(error).__name__} L{line}") from None
