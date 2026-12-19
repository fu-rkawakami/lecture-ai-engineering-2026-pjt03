"""M-4/M-5. Verify the local reader through its public GETs, without operator credentials."""

import json
from datetime import date
from http.client import HTTPConnection, HTTPException
from urllib.parse import quote

from pjt03.common.clock import Clock, millis
from pjt03.common.config import digest, encoded
from pjt03.daily import pages
from pjt03.daily.desk import Desk, minute
from pjt03.daily.http import PORT

READER_PORT = 8767


def _reader_get(path, media):
    connection = HTTPConnection("127.0.0.1", READER_PORT, timeout=3)
    try:
        connection.request(
            "GET", path, headers={"X-PJT03-Reader": "local", "Cache-Control": "no-cache"}
        )
        with connection.getresponse() as response:
            if response.status != 200 or response.headers.get_content_type() != media:
                raise ValueError
            body = response.read(2_000_001)
            if not body or len(body) > 2_000_000:
                raise ValueError
            return body
    finally:
        connection.close()


def verify_reader(desk, issue):
    """Verify the same-origin Next.js shell and its live, answer-free JSON projections."""
    from pjt03.reader.contract import ApiError, validate
    from pjt03.reader.daily import DailyShelf
    from pjt03.reader.service import Reader, Role

    def get(path):
        return json.loads(_reader_get("/api/v1/news" + path, "application/json"))

    mode = "daily" if desk.permit.purpose == "daily" else "rehearsal"
    day = issue["sk"]
    api = Reader(DailyShelf(desk), Clock(), lambda: Role.READER)
    try:
        marker = f'<meta name="pjt03-edition" content="{mode}">'.encode()
        if marker not in _reader_get("/", "text/html"):
            return False
        if get("") != api.news():
            return False
        by_day = get(f"?since={day}&through={day}")
        if (
            by_day != api.news(since=day, through=day)
            or [i["entry_id"] for i in by_day["items"]] != issue["ids"]
        ):
            return False
        updates = issue.get("question_updates", [])
        for key in [*issue["ids"], *updates]:
            expected = api.detail(key)
            if key in updates and "question" not in expected:
                return False
            result = get("/" + key)
            validate("NewsDetail", result)
            # A different one-time token and expiry are expected on each GET.
            expected.pop("operation", None)
            result.pop("operation", None)
            if result != expected:
                return False
    except ValueError, RecursionError, ApiError:
        return False
    return True


def _matches(path: str, html: str) -> bool:
    expected = html.encode()
    connection = HTTPConnection("127.0.0.1", PORT, timeout=3)
    try:
        connection.request("GET", path, headers={"Cache-Control": "no-cache"})
        with connection.getresponse() as response:
            return (
                response.status == 200
                and response.headers.get_content_type() == "text/html"
                and response.read(len(expected) + 1) == expected
            )
    finally:
        connection.close()


def _identity(issue: dict) -> str:
    return digest(encoded([issue[k] for k in ("grant", "sk", "at", "ids", "seals")]))


def matches_issue(issue: dict | None, check: dict) -> bool:
    """Do not attach a retry or a receipt to a different publication."""
    return bool(
        issue
        and type(issue.get("at")) is int
        and isinstance(issue.get("ids"), list)
        and isinstance(issue.get("seals"), list)
        and check.get("issue") == _identity(issue)
    )


def confirmed_at(issue: dict, check: dict) -> int | None:
    """No evidence, a different issue or a late response cannot prove on-time delivery."""
    if check.get("state") != "OK" or not matches_issue(issue, check):
        return None
    at = check.get("at")
    day = date.fromisoformat(issue["sk"])
    deadline = millis(minute(day, 7, 15))
    if type(at) is int and millis(minute(day, 7)) <= issue["at"] <= at <= deadline:
        return at
    return None


def verify(desk: Desk, issue: dict, *, include_reader: bool = True) -> str:
    """Compare the actual responses to the same day's published, reader-safe projections."""
    from pjt03.common.config import OperationsLedger

    if type(desk.store.settings) is OperationsLedger:
        from pjt03.operations.probe import verify_remote

        return verify_remote(desk, issue)
    day = issue["sk"]
    all_items, status = desk.listing()
    today = [item for item in all_items if item["date"] == day]
    if [item["id"] for item in today] != issue["ids"]:
        return "ISSUE_CHANGED"
    try:
        if not _matches("/", pages.index(all_items, status, "", "", "", "")):
            return "INDEX_MISMATCH"
        if not _matches(
            f"/?since={day}&through={day}", pages.index(today, status, "", "", day, day)
        ):
            return "SEARCH_MISMATCH"
        for item in today:
            if not _matches("/news/" + quote(item["id"], safe=""), pages.detail(item)):
                return "DETAIL_MISMATCH"
        if include_reader and not verify_reader(desk, issue):
            return "READER_MISMATCH"
    except OSError, HTTPException:
        return "WEB_UNREACHABLE"
    # Do not certify a version that was withdrawn while the pages were being read.
    if (
        desk.listing(since=day, through=day)[0] != today
        or [desk.store.get("NEWS", i).get("seal") for i in issue["ids"]] != issue["seals"]
    ):
        return "ISSUE_CHANGED"
    return ""


def check_delivery(desk: Desk, issue: dict) -> dict:
    """Retry only verification, never reselect, regenerate or republish an issue."""
    key = issue["sk"]
    row = desk.store.get("WEB_CHECK", key)
    if confirmed_at(issue, row) is not None:
        return row
    reason = verify(desk, issue)
    now = desk.now()
    desk.check(now, issue["grant"])
    if now.date().isoformat() != key or millis(now) > millis(minute(now.date(), 7, 15)):
        reason = "WEB_LATE"
    if reason:
        row["last_failure"] = reason
    row.update(
        pk="WEB_CHECK",
        sk=key,
        issue=_identity(issue),
        state="CHECK_REQUIRED" if reason else "OK",
        reason=reason,
        at=millis(now),
        attempts=row.get("attempts", 0) + 1,
    )
    desk.store.commit(row, active_grant=issue["grant"])
    return row
