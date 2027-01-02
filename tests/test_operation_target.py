"""An operation belongs to the ledger, the run and the readers it was issued for. Synthetic only."""

import pytest
from manual_case import current, pin
from test_answer_race import ENDED, WAITS, Opened, during_the_wait, waits
from test_approval_target import NEXT, TARGET, A, decide, desk, prepare, publish, rename_run
from test_early_operations import isolated as isolated
from test_interests import choice
from test_operations import env as env

from pjt03.common.config import digest, encoded
from pjt03.operations import manual

waits = waits  # A fixture of the answers.
REFUSED = (409, ENDED)
GONE = (404, "UNAVAILABLE")


def show(isolated, monkeypatch, pinned):
    prepare(isolated, monkeypatch, pinned=pinned, with_question=True)
    decide(isolated, "approve_both")
    assert publish(isolated)["ids"] == [A]
    return Opened(isolated, A, "owner", desk(isolated).store)


@pytest.fixture
def opened(isolated, monkeypatch):
    return show(isolated, monkeypatch, True)


def keys(opened):
    return [row["sk"] for row in opened.store.query("OP", "") if "entry" in row]


def old_key(opened):
    return digest(encoded(["owner", opened.body["operation_id"]]))


def test_the_page_and_the_answer_use_one_key(opened):
    secret = opened.body["operation_id"]
    assert keys(opened) == [digest(encoded(["owner", secret, TARGET]))]
    assert not opened.answer()["already_counted"]
    assert opened.answer()["already_counted"]
    assert len(keys(opened)) == opened.total() == 1


def test_a_key_from_before_the_pin_still_works_until_the_pin(isolated, monkeypatch):
    opened = show(isolated, monkeypatch, False)
    assert keys(opened) == [old_key(opened)]
    assert not opened.answer()["already_counted"]
    assert opened.answer()["already_counted"]
    pin(isolated, monkeypatch, current(isolated))
    opened.store = desk(isolated).store
    assert keys(opened) == [old_key(opened)]  # Still stored, and never looked for.
    assert opened.refused() == REFUSED
    opened.body, _ = opened.open()
    assert not opened.answer()["already_counted"]


@pytest.mark.parametrize("used", [False, True])
def test_an_operation_ends_with_its_run(isolated, opened, used):
    if used:
        opened.answer()
    rename_run(isolated)
    assert opened.refused() == REFUSED
    assert (opened.total(), desk(isolated).target["run"]) == (int(used), NEXT)
    opened.body, _ = opened.open()
    assert not opened.answer()["already_counted"]
    assert opened.answer()["already_counted"]
    assert opened.total() == 1 + used


@pytest.mark.parametrize("used", [False, True])
@pytest.mark.parametrize("field", ["ledger", "run", "readers"])
def test_every_part_of_the_target_counts(opened, monkeypatch, field, used):
    if used:
        opened.answer()
    with monkeypatch.context() as patch:
        patch.setattr(manual.Run, "target", dict(TARGET, **{field: "other"}))
        assert opened.refused() == REFUSED
    assert opened.answer()["already_counted"] is used


@pytest.mark.parametrize("used", [False, True])
@pytest.mark.parametrize("change", ["withdraw", "revoke"])
def test_a_hidden_article_comes_before_the_old_run(isolated, opened, change, used):
    if used:
        opened.answer()
    rename_run(isolated)
    getattr(opened, change)()
    assert opened.refused() == GONE
    assert opened.total() == used


def test_a_run_that_changes_during_the_wait_ends_the_operation(isolated, opened, monkeypatch):
    waited = during_the_wait(opened, monkeypatch, lambda: rename_run(isolated))
    assert opened.refused() == (409, "RUN_CHANGED")
    assert waited == WAITS[:1] and opened.total() == 0
    opened.store = desk(isolated).store
    assert opened.refused() == REFUSED


def test_an_interest_outlives_the_run(isolated, opened):
    """It names the article and its version, not the run."""
    article = dict(entry_id=A, entry_version=opened.body["entry_version"])
    assert choice(isolated, article, True, "owner")
    before = [row["sk"] for row in opened.store.query("OP", "INTEREST#")]
    rename_run(isolated)
    assert choice(isolated, article, None, "owner")
    assert choice(isolated, article, True, "owner")
    store = desk(isolated).store
    assert [row["sk"] for row in store.query("OP", "INTEREST#")] == before
    (total,) = store.query("STATS", "INTEREST#")
    assert total["count"] == 1
    assert not choice(isolated, article, False, "owner")
