"""Export a self-contained simulation from synthetic data, never from a live DB."""

import json
import re
from dataclasses import asdict
from datetime import datetime, timedelta
from itertools import product
from pathlib import Path

from moto import mock_aws

from pjt03.adapters.dynamo import Store, create_fixture_table, test_client
from pjt03.adapters.feed_http import Reply
from pjt03.administration.metrics import measure
from pjt03.administration.policy import DEFAULTS
from pjt03.administration.registry import inspect_reply
from pjt03.common.clock import FixtureClock, millis
from pjt03.common.config import LOCAL_ENDPOINT, Settings, encoded
from pjt03.delivery.edition import Book
from pjt03.editorial.checks import quantities
from pjt03.editorial.review import Review
from pjt03.editorial.selection import ROOT, TOPICS, sample_exclusion
from pjt03.entrypoints.rehearsal import FEEDS, SAMPLE, feed_for, fixture_rss, rehearse
from pjt03.entrypoints.sources import render as source_page
from pjt03.learning.practice import Profile, present

ASSETS = Path(__file__).parent / "preview_assets"


def short_day(at):
    return f"{at.month}月{at.day}日"


def weekday(at):
    return f"{short_day(at)}（{'月火水木金土日'[at.weekday()]}）"


def figure(report, row):
    """Only two authored illustrations. Read their measurements from checked text."""
    spec = row.get("illustration")
    if not spec:
        return None
    unit = spec["unit"]
    values = re.findall(r"(\d+(?:\.\d+)?)" + re.escape(unit), report.article.summary)
    facts = quantities(" ".join(report.event.lead.facts))
    if len(values) != len(spec["rows"]) or not all((v, unit) in facts for v in values):
        raise ValueError("ILLUSTRATION_MISMATCH")
    maximum = max(100 if unit == "%" else 1, *map(float, values))
    return dict(
        caption=spec["caption"],
        unit="ms" if unit == "ミリ秒" else unit,
        rows=[
            (name, v, context, round(100 * float(v) / maximum, 1))
            for (name, context), v in zip(spec["rows"], values, strict=True)
        ],
    )


def detail(r, row):
    if r.reason == "NUMBER_MISMATCH":

        def numbers(text):
            return "、".join(sorted(n + u for n, u in quantities(text))) or "該当なし"

        facts = numbers(" ".join(r.event.lead.facts))
        draft = numbers(row["responses"]["article"]["summary"])
        return f"出典の数値は{facts}、要約案は{draft}。一致しないため保留しました。"
    return r.selection.reason if r.selection else r.reason


def source_example(morning, book, examples, simulated_now):
    at = morning.delivery_at
    metrics = measure(morning.reports, book, at)
    rows = []
    available = {}
    for name, source in FEEDS.values():
        fields = DEFAULTS | dict(
            name=name,
            feed_url=source.feed_url,
            terms=source.feed_url + "terms",
            reviewed_on=source.reviewed_on,
            allow_fetch=True,
            allow_metadata=True,
            allow_description_hash=True,
            allow_model_input=True,
            hours_jst=source.hours_jst,
            min_interval_s=source.min_interval_s,
        )
        items = [r for url, r in examples.items() if feed_for(url) == source]
        clock = FixtureClock(max(datetime.fromisoformat(row["when"]) for row in items))
        sample = inspect_reply(Reply(200, fixture_rss(items)), source, clock)
        available[source.feed_url] = sample
        if source.source_id not in metrics:
            extra = fields
            continue
        rows.append(
            dict(
                id=source.source_id,
                fields=fields,
                status="ACTIVE",
                checked=millis(morning.collected_at),
                last=millis(morning.collected_at),
                reason="OK",
                wait=0,
                passed=True,
            )
        )
    return dict(
        state=dict(revision=1, entries=rows, now=millis(simulated_now)),
        demo=dict(
            metrics=metrics,
            previews=available,
            extra=extra,
            day=short_day(at),
            received=morning.received,
            events=len(morning.reports),
            related=sum(bool(r.selection and r.selection.included) for r in morning.reports),
            published=len(book.find(at)),
        ),
    )


def preview_data(store: Store) -> dict:
    # Do not accept a path, URL, query or environment override for the fixture.
    nights = rehearse(store)
    examples = {row["url"]: row for row in json.loads(SAMPLE.read_bytes())}
    book = Book()
    for night in nights:
        reviews = []
        for report in night.reports:
            if report.status != "READY":
                continue
            item = Review(report)
            signoff = night.delivery_at - timedelta(minutes=30)
            item.approve_article(item.article_id, signoff, "手元の再現試験")
            if report.question:
                item.approve_question(item.question_id, signoff, "模擬設問の確認")
            reviews.append(item)
        book.publish(night.delivery_at, reviews)

    morning, follow = nights
    start = morning.delivery_at + timedelta(minutes=90)
    day7 = follow.delivery_at + timedelta(minutes=90)
    first = book.find(start)
    later = book.find(day7, since=day7.date())
    cards = []
    for item in [*first, *later]:
        r = item.review.report
        selection = r.selection
        when = start if item in first else day7
        card = dict(
            key=item.key,
            announced=short_day(r.event.lead.announcement.day),
            figure=figure(r, examples[r.event.lead.url]),
            proof=[
                r.proof.refs("title", "summary"),
                r.proof.refs("explanation", "focus", "discussion"),
            ],
            claims=[asdict(c) for c in r.proof.claims],
            version=item.article_id[:8],
            approved=item.review.article_ok is not None,
            title=r.article.title,
            body=asdict(r.article),
            issuer=r.event.lead.announcement.issuer,
            lecture=selection.primary,
            related=selection.related,
            relation=selection.relation,
            topic=selection.topic,
            decision=TOPICS[selection.topic]["decision"],
            reason=selection.reason,
            sources=[dict(title=s.title, url=s.url, facts=s.facts) for s in r.event.stories],
        )
        if item.can_answer(when):
            view = present(r.question, item.question_id)
            q = view.quiz
            matrix = {}
            for a, b in product(range(3), repeat=2):
                person = Profile()
                result = person.answer(
                    "example", item, item.question_id, when, *view.original(a, b)
                )
                before = person.plan(q.topic, when + timedelta(days=7, seconds=-1), book)
                due = person.plan(q.topic, when + timedelta(days=7), book)
                matrix[f"{a}{b}"] = dict(
                    choice=result.choice,
                    reason=result.reason,
                    before=before.status,
                    after=due.status,
                    target=due.target,
                )
            card.update(quiz=asdict(q), matrix=matrix)
        cards.append(card)

    inspect = sample_exclusion(
        [r.selection for r in morning.reports if r.selection], morning.delivery_at, set(), set()
    )
    fees = []
    for stage, label in (
        ("select", "選定"),
        ("article", "原稿"),
        ("check", "照合"),
        ("question", "設問"),
    ):
        calls = [c for report in morning.reports for c in report.calls if c.stage == stage]
        if calls:
            fees.append(
                dict(
                    stage=stage,
                    label=label,
                    model=calls[0].route.model,
                    count=len(calls),
                    micros=sum(c.estimated_micro_usd for c in calls),
                )
            )
    log = [
        dict(
            title=r.article.title if r.article else r.event.lead.title,
            status=r.status,
            inspect=bool(inspect and r.selection == inspect),
            reason=r.reason,
            urls=len(r.event.stories),
            detail=detail(r, examples[r.event.lead.url]),
            stages=[c.stage for c in r.calls],
            strength=r.selection.strength if r.selection else None,
        )
        for r in morning.reports
    ]
    admin = source_example(morning, book, examples, day7)
    # Verify the real read and recommendation paths after a simulated correction.
    exercise = next(item for item in first if item.can_answer(start))
    learner = Profile()
    wrong = (exercise.review.report.question.answer[0] + 1) % 3
    learner.answer("withdrawal", exercise, exercise.question_id, start, wrong, 0)
    exercise.review.close(exercise.article_id, day7, "架空記事の訂正")
    correction = dict(
        key=exercise.key,
        visible=[s.key for s in book.find(day7, through=start.date())],
        direct=book.read(exercise.key, day7) is not None,
        plan=learner.plan(exercise.review.report.selection.topic, day7, book).status,
    )
    return dict(
        clock=dict(
            edition=f"{morning.delivery_at.year}年{weekday(morning.delivery_at)}　{morning.delivery_at:%H:%M}",
            collection=f"{short_day(morning.collected_at)} {morning.collected_at:%H:%M}",
            start=f"{short_day(start)} {start:%H:%M}",
            week=weekday(day7),
            before=f"{day7 - timedelta(seconds=1):%H:%M:%S}",
            due=f"{day7:%H:%M:%S}",
            again=short_day(day7 + timedelta(days=7)),
        ),
        admin=admin,
        cards=cards,
        first=[s.key for s in first],
        log=log,
        fees=fees,
        received=morning.received,
        correction=correction,
    )


def render(data: dict) -> str:
    # Embedded, authored data only. Do not interpret a string as an HTML tag.
    raw = (
        encoded(data)
        .decode()
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )
    html = (ASSETS / "page.html").read_text()
    return (
        html.replace("/* CSS */", (ASSETS / "preview.css").read_text())
        .replace("/* SCRIPT */", (ASSETS / "preview.js").read_text())
        .replace("__DATA__", raw)
    )


def build_pages() -> tuple[str, str]:
    with mock_aws():
        client = test_client()
        try:
            store = Store(client, Settings("local", "dev", LOCAL_ENDPOINT))
            create_fixture_table(client, store.table)
            data = preview_data(store)
            admin = data.pop("admin")
            return render(data), source_page(**admin)
        finally:
            client.close()


def build() -> str:
    return build_pages()[0]


if __name__ == "__main__":
    html, sources = build_pages()
    directory = ROOT / "preview"
    directory.mkdir(exist_ok=True)
    (directory / "index.html").write_text(html)
    (directory / "sources.html").write_text(sources)
    print("preview/index.html をブラウザで開いてください。架空データのみ。外部通信なし。")
