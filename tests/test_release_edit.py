"""A product that failed a second check needs a fresh check and owner approval."""

import json

import pytest
from test_auto_repair import replies
from test_early_discovery import request_draft, services
from test_early_operations import isolated as isolated
from test_operations import call, wake
from test_operations import env as env
from test_operator_quality import desk, save

from pjt03.adapters import models
from pjt03.common.config import Hold
from pjt03.daily import early, jobs
from pjt03.daily.revision import fields_for
from pjt03.operations import release_edit


@pytest.fixture
def review(isolated, monkeypatch):
    # The shared synthetic feed was published before the new product review policy.
    monkeypatch.setattr(jobs, "GROUNDED_EDITION", early.START.date())
    store, clock = isolated
    calls, get, search = services(isolated, monkeypatch, empty=True)
    assert wake(isolated) == "WAITING"
    request_draft(isolated, call(isolated, "admin/discovery"))
    clock.at = early.START.replace(hour=18, minute=3)
    send = models.send_once
    replies(monkeypatch, calls, "judge", final="fail")
    assert wake(isolated) == "DONE"
    (item,) = desk(isolated)["articles"]
    return item, calls, get, search, send


def edit(isolated, item, **changes):
    data = dict(
        id=item["id"],
        version=item["version"],
        kind="release_hold",
        changes={k: item[k] for k in fields_for(item)} | changes,
        reason="見出しを修正",
        review={"seconds": 5, "human": "error"},
    )
    return call(isolated, "admin/edit", data)


def test_release_recheck_keeps_discussion_out_of_evidence(isolated, review, monkeypatch):
    item, calls, _, _, send = review
    edit(isolated, item, discussion="999件に増えたらどう検討しますか？")

    def capture(route, instruction, data, *args, **kwargs):
        assert "999件" not in str(json.loads(data))
        return send(route, instruction, data, *args, **kwargs)

    monkeypatch.setattr(models, "send_once", capture)
    before = calls[:]
    isolated[1].advance(900)
    wake(isolated)
    (ready,) = desk(isolated)["articles"]
    assert calls == before + ["check"]
    assert ready["state"] == "READY" and "999件" in ready["discussion"]


def test_held_product_recheck(isolated, review, monkeypatch):
    store, clock = isolated
    item, calls, get, search, send = review
    assert item["state"] == "HELD" and item["editable"] and item["release_hold"]
    assert item["findings"][0]["category"] == "矛盾" and item["edition"] == 2
    assert not list(store.query("NEWS", ""))
    with pytest.raises(Hold):
        save(isolated, item, "approve")
    with pytest.raises(Hold):
        edit(isolated, item)
    before = calls[:]
    title = item["title"].removesuffix("の検証")
    edit(isolated, item, title=title)
    assert calls == before
    with pytest.raises(Hold):
        edit(isolated, item, title=title)
    (pending,) = desk(isolated)["articles"]
    assert pending["state"] == "RECHECK" and not pending["editable"]
    monkeypatch.setattr(models, "send_once", send)
    clock.advance(900)
    wake(isolated)
    (passed,) = desk(isolated)["articles"]
    assert passed["state"] == "READY" and passed["edition"] == 3 and passed["title"] == title
    assert passed["id"] != item["id"]
    assert calls == before + ["check"] and (get.call_count, search.call_count) == (4, 2)
    assert not call(isolated, "v1/news")["items"]
    with pytest.raises(Hold):
        save(isolated, item, "approve")
    save(isolated, passed, "approve")


def test_full_queue_and_stale_grant(isolated, review, monkeypatch):
    store, clock = isolated
    item, calls, *_ = review
    with monkeypatch.context() as patch:
        patch.setattr(release_edit, "occupied", lambda *a: 3)
        assert not desk(isolated)["articles"][0]["editable"]
        with pytest.raises(Hold):
            edit(isolated, item, title="修正した見出し")
    edit(isolated, item, title="修正した見出し")
    before = calls[:]
    setup = store.get("SETUP", "READY")
    setup["release_grants"].clear()
    store.commit(setup)
    assert not desk(isolated)["articles"]
    clock.advance(900)
    wake(isolated)
    assert calls == before and not list(store.query("NEWS", ""))


def test_retry_after_capacity_conflict_cannot_send_twice(isolated, review, monkeypatch):
    from pjt03.adapters.dynamo import Conflict

    store, clock = isolated
    item, calls, _, _, send = review
    monkeypatch.setattr(models, "send_once", send)
    edit(isolated, item, title=item["title"].removesuffix("の検証"))
    before = calls[:]
    clock.advance(900)
    # Competing operator takes the final review slot after the model has replied.
    with monkeypatch.context() as patch:
        commit = store.commit

        def race(*rows, **kwargs):
            if any(r["pk"] == "NEWS" for r in rows):
                raise Conflict
            return commit(*rows, **kwargs)

        patch.setattr(type(store), "commit", lambda self, *args, **kwargs: race(*args, **kwargs))
        assert wake(isolated) == "CONFLICT"
    assert not list(store.query("NEWS", ""))
    assert calls == before + ["check"]
    # Bypass the scheduler's own duplicate check to simulate a competing worker.
    from pjt03.daily.desk import Desk
    from pjt03.operations.runtime import active

    worker = Desk(store, clock, active(store, clock.now()))
    day = early.issue_date(clock.now(), "early")
    assert release_edit.recheck(worker, day) == dict(state="WAITING")
    with monkeypatch.context() as patch:
        patch.setattr(release_edit, "occupied", lambda *a: 3)
        clock.advance(900)
        wake(isolated)
        assert desk(isolated)["articles"][0]["state"] == "RECHECK"
    clock.advance(900)
    wake(isolated)
    (passed,) = desk(isolated)["articles"]
    assert passed["state"] == "READY" and calls == before + ["check"]
    assert store.get("NEWS", passed["id"])["repair_comparison"] == item["repair_comparison"]
    assert not desk(isolated)["product_holds"]


def test_failed_recheck_and_expiry_cannot_publish(isolated, review):
    from datetime import timedelta

    store, clock = isolated
    item, calls, *_ = review
    edit(isolated, item, title=item["title"].removesuffix("の検証"))
    clock.advance(900)
    wake(isolated)
    (again,) = desk(isolated)["articles"]
    assert again["edition"] == 3 and again["state"] == "HELD" and again["editable"]
    assert again["findings"][0]["category"] == "矛盾"
    with pytest.raises(Hold):
        save(isolated, again, "approve")
    edit(isolated, again, title="新しく修正した見出し")
    before = calls[:]
    clock.at = early.START.replace(hour=6, minute=45) + timedelta(days=1)
    assert not desk(isolated)["articles"]
    with pytest.raises(Hold):
        edit(isolated, again, title="さらに修正")
    assert not list(store.query("NEWS", "")) and calls == before


def test_number_from_another_fact_is_listed_as_a_finding(isolated, review, monkeypatch):
    _, clock = isolated
    item, calls, _, _, send = review
    edit(isolated, item, title=item["title"].removesuffix("の検証"))

    def wrong_source(route, instruction, data, *args, **kwargs):
        reply = send(route, instruction, data, *args, **kwargs)
        result = json.loads(reply.body["text"])
        if calls[-1] == "check":
            tags = {tag for tag, _, text in json.loads(data)["sentences"] if "84%" in text}
            last = json.loads(data)["source_data"]["facts"][-1][0]
            for claim in result["claims"]:
                if claim["tag"] in tags:
                    claim["verdicts"][0]["evidence"] = [last]
        reply.body["text"] = json.dumps(result, ensure_ascii=False)
        return reply

    monkeypatch.setattr(models, "send_once", wrong_source)
    clock.advance(900)
    wake(isolated)
    (held,) = desk(isolated)["articles"]
    assert held["state"] == "HELD" and held["issue"] == "根拠不足"
    assert {f["category"] for f in held["findings"]} == {"OUTSIDE_EVIDENCE"}
    before = calls[:]
    assert before[-1] == "check"  # The wrong reference must never start a rewrite.
    clock.advance(900)
    wake(isolated)
    assert calls == before and desk(isolated)["articles"] == [held]


def test_manual_cutoff_keeps_last_wake_for_already_requested_edits(isolated, review):
    from datetime import timedelta

    _, clock = isolated
    item, calls, *_ = review
    before = calls[:]
    clock.at = early.START.replace(hour=6, minute=30) + timedelta(days=1)
    (closed,) = desk(isolated)["articles"]
    assert closed["edit_closed"] and not closed["editable"]
    with pytest.raises(Hold):
        edit(isolated, item, title=item["title"].removesuffix("の検証"))
    assert calls == before


def test_check_requires_the_current_lease_and_time_to_finish(isolated, review):
    from datetime import timedelta

    from pjt03.common.clock import millis
    from pjt03.daily.desk import Desk
    from pjt03.operations.runtime import active

    store, clock = isolated
    item, calls, *_ = review
    edit(isolated, item, title=item["title"].removesuffix("の検証"))
    before = calls[:]
    worker = Desk(store, clock, active(store, clock.now()))
    day = early.issue_date(clock.now(), "early")
    (entry,) = release_edit._entries(worker, day)
    row = entry["draft"]
    args = (worker, day, row["sk"], row["review_version"])
    row["lease_until"] = millis(clock.now()) + 780_000
    release_edit._save(worker, day, entry)
    release_edit.validate_request(*args, entry["revision"])
    with pytest.raises(Hold) as exc:
        release_edit.validate_request(*args, entry["revision"] - 1)
    assert exc.value.reason == "REVISION_MISMATCH"
    clock.at = early.START.replace(hour=6, minute=44) + timedelta(days=1)
    row["lease_until"] = millis(clock.now()) + 780_000
    release_edit._save(worker, day, entry)
    with pytest.raises(Hold) as exc:
        release_edit.validate_request(*args, entry["revision"])
    assert exc.value.reason == "WINDOW_CLOSED"
    assert calls == before


def test_release_edit_uses_review_limit_not_issue_limit(isolated, review, monkeypatch):
    from pjt03.daily.desk import Desk
    from pjt03.operations.runtime import active
    from pjt03.operations.shared_run import Scoped

    store, clock = isolated
    item, calls, _, _, send = review
    worker = Desk(store, clock, active(store, clock.now()))
    day = early.issue_date(clock.now(), "early")
    # Apply the later five-slot publication policy to the synthetic edition.
    monkeypatch.setattr("pjt03.daily.desk.policy_day", lambda _: early.LAST.date())
    assert worker.review_limit(day) == worker.issue_limit(day) == 5
    monkeypatch.setattr(store, "review_limit", Scoped.review_limit, raising=False)
    assert worker.issue_limit(day) == 5 and worker.review_limit(day) == 20

    # Use actual NEWS rows so the same limit applies before and after the check.
    def add(count):
        store.commit(
            *[
                dict(
                    pk="NEWS",
                    sk=f"draft-{n}",
                    state="READY",
                    grant=worker.permit.grant,
                    due=str(day),
                )
                for n in count
            ]
        )

    add(range(17))
    assert release_edit.samples(worker)[0]["editable"]
    add(range(17, 21))
    assert not release_edit.samples(worker)[0]["editable"]
    with pytest.raises(Hold, match="DRAFT_LIMIT"):
        edit(isolated, item, title="修正した見出し")

    def change(n, state):
        row = store.get("NEWS", f"draft-{n}")
        row["state"] = state
        store.commit(row)

    change(20, "REJECTED")
    assert not release_edit.samples(worker)[0]["editable"]
    change(19, "REJECTED")
    assert release_edit.samples(worker)[0]["editable"]
    before = calls[:]
    title = item["title"].removesuffix("の検証")
    edit(isolated, item, title=title)
    monkeypatch.setattr(models, "send_once", send)
    clock.advance(900)
    change(19, "READY")
    assert release_edit.recheck(worker, day) is None
    assert release_edit.samples(worker)[0]["state"] == "RECHECK"
    assert calls == before
    change(19, "REJECTED")
    assert release_edit.recheck(worker, day) == {"state": "READY"}
    assert release_edit.occupied(worker.rows(), str(day)) == 20
    assert calls == before + ["check"] and not call(isolated, "v1/news")["items"]
    assert worker.issue_limit(day) == 5
