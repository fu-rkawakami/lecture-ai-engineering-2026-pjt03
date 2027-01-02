"""What is shown, saved and checked is one end: the first real one, in whole seconds."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from manual_case import current
from test_answer_race import (
    ENDED,
    Opened,
    add_official,
    check_an_end,
    only_receipt,
    opened,
    waits,
)
from test_approval_target import A, decide, desk, prepare, publish
from test_daily_cycle import MORNING
from test_early_operations import isolated as isolated
from test_interests import ONE
from test_manual_visibility import END, NOW
from test_operations import call
from test_operations import env as env
from test_reapproval import full_text, paper

from pjt03.common.config import Hold
from pjt03.operations.releases import publication_end
from pjt03.reader.contract import ApiError

opened, waits = opened, waits  # Fixtures of the answers.
REFUSED = (409, ENDED)
GONE = (404, "UNAVAILABLE")
PART = timedelta(milliseconds=900)
only_daily = pytest.mark.parametrize("opened", ["daily"], indirect=True)


def show(ledger, key=A, user="owner", store=None):
    """Open the article and return the one end of its new operation."""
    opened = Opened(ledger, key, user, store or desk(ledger).store)
    before = {row["sk"] for row in opened.store.query("OP", "")}
    operation = call(ledger, "v1/news/" + key, user=user)["operation"]
    opened.body["operation_id"] = operation["operation_id"]
    (saved,) = [r["expires_at"] for r in opened.store.query("OP", "") if r["sk"] not in before]
    shown = datetime.fromisoformat(operation["operation_expires_at"])
    assert shown.timestamp() == saved
    return opened, shown


def whole_page(isolated, monkeypatch, end, *, pinned=True, with_question=True):
    """The text may be kept for ten days. Only the permission to publish it ends early."""
    prepare(isolated, monkeypatch, pinned=pinned, with_question=with_question)
    full_text(isolated, end)
    decide(isolated, "approve_both" if with_question else "approve")
    assert publish(isolated)["ids"] == [A]


@pytest.mark.parametrize("used", [False, True])
@pytest.mark.parametrize("pinned", [False, True])
def test_the_permission_to_publish_ends_first(isolated, monkeypatch, pinned, used):
    whole_page(isolated, monkeypatch, NOW + timedelta(seconds=120) + PART, pinned=pinned)
    opened, shown = show(isolated)
    assert shown == NOW + timedelta(seconds=120)
    isolated[1].at = shown - timedelta(milliseconds=1)
    if used:
        assert not opened.answer()["already_counted"]
        assert opened.answer()["already_counted"]
    isolated[1].at = shown
    # On a pinned ledger, READ#NEWS expires at the floored integer second (`shown`).
    assert opened.refused() == (GONE if pinned else REFUSED)
    isolated[1].at = shown + PART - timedelta(milliseconds=1)
    assert opened.refused() == (GONE if pinned else REFUSED)
    isolated[1].at = shown + PART
    assert opened.refused() == GONE
    isolated[1].at = NOW
    assert opened.total() == used


@pytest.mark.parametrize("pinned", [False, True])
@pytest.mark.parametrize("moment", ["before", "sending"])
@pytest.mark.parametrize("used", [False, True])
def test_that_second_may_come_at_the_write(isolated, monkeypatch, pinned, used, moment):
    whole_page(isolated, monkeypatch, NOW + timedelta(seconds=120) + PART, pinned=pinned)
    opened = Opened(isolated, A, "owner", desk(isolated).store)
    end = NOW + timedelta(seconds=120)
    check_an_end(opened, monkeypatch, moment, used, end, GONE if pinned else REFUSED)


@pytest.mark.parametrize("minutes", [5, 20])
def test_the_rights_of_a_manual_article(isolated, monkeypatch, minutes):
    """Its storage ends in the same second, and hides the article itself."""
    end = NOW + timedelta(minutes=minutes) + PART
    prepare(isolated, monkeypatch, ends=(end, END), with_question=True)
    decide(isolated, "approve_both")
    publish(isolated)
    opened, shown = show(isolated)
    assert shown == NOW + timedelta(minutes=min(minutes, 15))
    isolated[1].at = shown
    assert opened.refused() == (GONE if minutes == 5 else REFUSED)


def test_the_storage_of_a_manual_paper(isolated, monkeypatch):
    key = paper(isolated, monkeypatch)["id"]
    decide(isolated, "approve_both", key)
    publish(isolated, current(isolated).day + timedelta(days=1))
    store = desk(isolated).store
    end = datetime.fromtimestamp(store.get("NEWS", key)["retention_until"], UTC)
    isolated[1].at = end - timedelta(minutes=5)
    assert show(isolated, key)[1] == end


@only_daily
@pytest.mark.parametrize("kind", ["service", "rights", "plan"])
def test_the_ends_of_daily_articles(opened, kind):
    end = MORNING + timedelta(minutes=5)
    if kind == "service":
        end = MORNING + timedelta(days=16)
    else:
        add_official(opened.store, **{kind: end + PART})
        opened.key = A
    only_receipt(opened, end - timedelta(minutes=5))
    opened, shown = show(opened.ledger, opened.key, ONE, opened.store)
    assert shown == end
    if kind != "service":  # Nothing at all is served after the service has ended.
        opened.clock.at = end
        assert opened.refused() == REFUSED


@only_daily
def test_a_daily_paper_outlives_the_plan_that_found_it(opened):
    add_official(opened.store, plan=MORNING)
    _, shown = show(opened.ledger, opened.key, ONE, opened.store)
    assert shown == MORNING + timedelta(minutes=15)


@only_daily
@pytest.mark.parametrize("used", [False, True])
@pytest.mark.parametrize("field", ["retention_until", "expires_at"])
def test_an_end_that_was_set_after_the_page_was_opened(opened, field, used):
    """A daily row has no end of its own, unless one is stored. It counts for both steps."""
    if used:
        opened.answer()
    end = MORNING + timedelta(minutes=5)
    row = opened.article()
    row.setdefault("published_revision", row["revision"])
    opened.store.commit(dict(row, **{field: int(end.timestamp())}))
    assert show(opened.ledger, opened.key, ONE, opened.store)[1] == end
    opened.clock.at = end - timedelta(milliseconds=1)
    assert opened.answer()["already_counted"] is used
    opened.clock.at = end
    assert opened.refused() == GONE  # The text itself has ended.


@pytest.mark.parametrize("pinned", [False, True])
def test_a_page_without_a_question_is_shown_until_its_own_end(isolated, monkeypatch, pinned):
    end = NOW + timedelta(seconds=120) + PART
    whole_page(isolated, monkeypatch, end, pinned=pinned, with_question=False)
    cutoff = NOW + timedelta(seconds=120) if pinned else end
    isolated[1].at = cutoff - timedelta(milliseconds=1)
    assert "operation" not in call(isolated, "v1/news/" + A)
    isolated[1].at = cutoff
    with pytest.raises(ApiError) as exc:
        call(isolated, "v1/news/" + A)
    assert (exc.value.status, exc.value.code) == GONE


def test_which_ends_count_once_an_article_is_published():
    binding = dict(until=90_000, discovery_plan=dict(until=50_000))
    official = dict(release=dict(rights=dict(until=60_000)))

    def end(row, until=80_000, **scope):
        return publication_end(
            row, dict(binding, **scope), SimpleNamespace(until=until), published=True
        )

    assert end({}) == 80_000
    assert end({}, until=99_000) == 90_000
    assert end(dict(retention_until=70, expires_at=75)) == 70_000
    assert end(dict(retention_until=75, expires_at=70)) == 70_000
    assert end(official) == 50_000
    assert end(official, discovery_plan=dict(until=65_000)) == 60_000
    # A manual run has no closing date. Its rows need an end, and `expires_at` is simulated there.
    assert end(dict(retention_until=70, expires_at=10), until=None) == 70_000
    for row in ({}, dict(expires_at=10), dict(retention_until=None)):
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            end(row, until=None)
