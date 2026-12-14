"""Export a self-contained simulation from synthetic data, never from a live DB."""

from dataclasses import asdict
from datetime import timedelta
from itertools import product
from pathlib import Path

from moto import mock_aws

from pjt03.adapters.dynamo import Store, create_fixture_table, test_client
from pjt03.common.config import LOCAL_ENDPOINT, Settings, encoded
from pjt03.delivery.edition import Book
from pjt03.editorial.review import Review
from pjt03.editorial.selection import ROOT, TOPICS
from pjt03.entrypoints.rehearsal import rehearse
from pjt03.learning.practice import Profile

ASSETS = Path(__file__).parent / "preview_assets"


def preview_data(store: Store) -> dict:
    # Do not accept a path, URL, query or environment override for the fixture.
    nights = rehearse(store)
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
            day=when.day,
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
            q = r.question
            matrix = {}
            for a, b in product(range(3), repeat=2):
                person = Profile()
                result = person.answer("example", item, item.question_id, when, a, b)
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

    log = [
        dict(
            title=r.article.title if r.article else r.event.lead.title,
            status=r.status,
            reason=r.reason,
            urls=len(r.event.stories),
            why=r.selection.reason if r.selection else "",
            stages=[c.stage for c in r.calls],
            strength=r.selection.strength if r.selection else None,
        )
        for r in morning.reports
    ]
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
        cards=cards,
        first=[s.key for s in first],
        log=log,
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


def build() -> str:
    with mock_aws():
        client = test_client()
        try:
            store = Store(client, Settings("local", "dev", LOCAL_ENDPOINT))
            create_fixture_table(client, store.table)
            return render(preview_data(store))
        finally:
            client.close()


if __name__ == "__main__":
    html = build()
    directory = ROOT / "preview"
    directory.mkdir(exist_ok=True)
    (directory / "index.html").write_text(html)
    print("preview/index.html をブラウザで開いてください。架空データのみ。外部通信なし。")
