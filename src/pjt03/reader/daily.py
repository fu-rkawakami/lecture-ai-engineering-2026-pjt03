"""Read-through projection of approved Desk editions. No approval or draft access."""

from dataclasses import dataclass
from datetime import datetime

from pjt03.common.clock import JST
from pjt03.common.config import Hold, digest, encoded
from pjt03.daily.desk import Desk
from pjt03.editorial.checks import Article, Question, read_article
from pjt03.reader.contract import ApiError, validate


@dataclass(frozen=True)
class Byline:
    primary: int
    related: tuple[int, ...]
    relation: str


@dataclass(frozen=True)
class Report:
    article: Article
    selection: Byline
    question: Question | None


@dataclass(frozen=True)
class DailyEntry:
    desk: Desk
    key: str
    revision: int
    article_id: str
    question_id: str | None
    published_at: datetime
    report: Report
    source: str
    url: str
    news_kind: str
    sources: tuple[dict, ...] = ()
    announced: str | None = None
    published_view: bool = True

    @property
    def current_question(self):
        return self.question_id

    def visible(self, now):
        try:
            return (
                self.desk.detail(self.key, allow_published_view=self.published_view)["version"]
                == self.revision
            )
        except Hold:
            return False

    def can_answer(self, now):
        return self.question_id is not None and self.visible(now)


def _sources(row):
    if row.get("sources"):
        return tuple(row["sources"])
    source = {"issuer": row["source"], "url": row["url"]}
    if row.get("source_kind"):
        source["kind"] = row["source_kind"]
    if row.get("source_date"):
        source["published"] = row["source_date"]
    return (source,)


def _card(row):
    return dict(
        entry_id=row["id"],
        **(
            {"source_names": list(dict.fromkeys(s["issuer"] for s in _sources(row)))}
            if row.get("sources") or row.get("source")
            else {}
        ),
        news_kind=row["news_kind"],
        **({"announced": row["announced"]} if row.get("announced") else {}),
        entry_version=entry_version(row),
        date=row["date"],
        title=row["title"],
        summary=row["summary"],
        primary=row["primary"],
        related=row.get("related", []),
    )


def entry_version(row):
    return digest(encoded(["article", _version(row)]))


def _version(row):
    return digest(encoded(["daily", row["id"], row["date"], row["version"]]))


class DailyShelf:
    def __init__(self, desk: Desk, *, published_view: bool = True):
        self.desk = desk
        self.published_view = published_view

    def read(self, key, now):
        try:
            row = self.desk.detail(key, allow_published_view=self.published_view)
        except Hold:
            return None
        if not row.get("sources") and not (row.get("source") and row.get("url")):
            return None
        sources = _sources(row)
        version = _version(row)
        question = (
            Question(**{"topic": row["topic"], **row["question"]}) if row["question"] else None
        )
        report = Report(
            read_article(row),
            Byline(row["primary"], tuple(row.get("related", ())), row["relation"]),
            question,
        )
        return DailyEntry(
            self.desk,
            key,
            row["version"],
            version,
            digest(encoded([version, row["question"]])) if question else None,
            datetime.fromisoformat(row["date"]).replace(tzinfo=JST),
            report,
            sources[0]["issuer"],
            sources[0]["url"],
            row["news_kind"],
            sources,
            row.get("announced"),
            self.published_view,
        )

    def news(self, filters):
        query = {k: v for k, v in filters.items() if k != "cursor"}
        try:
            rows, _ = self.desk.listing(**query)
            today = self.desk.now().date().isoformat()
            issue = self.desk.store.get("ISSUE", today)
            status, updated = "PENDING", None
            if issue and issue["grant"] == self.desk.permit.grant:
                live, _ = self.desk.listing(since=today, through=today)
                live = [item for item in live if not item.get("private_feature")]
                if issue["partial"]:
                    status = "PARTIAL" if live else "FAILED"
                elif live:
                    status = "PUBLISHED"
                else:
                    status = "WITHHELD" if issue["pending"] or issue["ids"] else "EMPTY"
                updated = datetime.fromtimestamp(issue["at"] / 1000, JST).isoformat()

            def cursor(key):
                return digest(encoded(["daily-page", key, query]))

            total = len(rows)
            today_count = sum(
                row["date"] == today and not row.get("private_feature") for row in rows
            )
            if "cursor" in filters:
                # Published imports have no ISSUE. The visible list defines rank.
                for index, row in enumerate(rows):
                    if cursor(row["id"]) == filters["cursor"]:
                        rows = rows[index + 1 :]
                        break
                else:
                    # A withdrawal removes a card, not its position in the immutable issue.
                    order = [key for ids in self.desk.issue_order().values() for key in ids]
                    for index, key in enumerate(order):
                        if cursor(key) == filters["cursor"]:
                            rest = set(order[index + 1 :])
                            rows = [r for r in rows if r["id"] in rest]
                            break
                    else:
                        raise ApiError(400, "INVALID_INPUT")
            page = dict(
                status=status,
                total=total,
                issue_day=today,
                today_count=today_count,
                updated_at=updated,
                items=[_card(r) for r in rows[:20]],
                next_cursor=cursor(rows[19]["id"]) if len(rows) > 20 else None,
            )
            validate("NewsPage", page)
            if any(self.desk.detail(r["id"])["version"] != r["version"] for r in rows[:20]):
                raise Hold("UNAVAILABLE")
            self.desk.check(self.desk.now())
            return page
        except Hold:
            raise ApiError(404, "UNAVAILABLE") from None
