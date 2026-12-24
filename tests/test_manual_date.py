from datetime import date, timedelta

import pytest
from test_early_operations import isolated as isolated
from test_operations import call
from test_operations import env as env

from pjt03.adapters.dynamo import Conflict
from pjt03.operations import manual
from pjt03.reader.contract import ApiError


def test_owner_starts_empty_and_stays_on_the_same_date(isolated):
    store, clock = isolated
    clock.at += timedelta(days=8)
    grant = store.get("SETUP", "READY")["grant"]
    store.commit(
        dict(pk="NEWS", sk="old", grant=grant),
        dict(pk="NIGHT", sk="2026-12-18", grant=grant, state="DONE"),
        dict(pk="ISSUE", sk="2026-12-18", grant=grant),
    )
    manual.start(store, clock, "owner")
    original = store.get(*manual.KEY)
    with pytest.raises(Conflict):
        manual.start(store, clock, "owner")
    for _ in range(2):
        assert call(isolated, "v1/session")["manual_day"] == "2026-12-18"
        page = call(isolated, "v1/news")
        assert page["issue_day"] == "2026-12-18" and page["status"] == "PENDING"
        assert page["items"] == [] and page["total"] == 0
        desk = call(isolated, "admin/desk")
        assert desk["manual_day"] == "2026-12-18" and not desk["articles"]
        assert "insights" not in desk and desk["metrics"]["published"] == 0
        assert not call(isolated, "admin/products/desk")["items"]
        clock.at += timedelta(days=1)
    for path in [
        "admin/early-report",
        "admin/products/rehearsal",
        "admin/pilot/desk",
        "v1/news/old",
    ]:
        with pytest.raises(ApiError):
            call(isolated, path)
    with pytest.raises(ApiError):
        call(isolated, "admin/desk", query="day=2026-12-19")
    with pytest.raises(ApiError):
        call(isolated, "admin/decision", body={"action": "approve"})
    with pytest.raises(ApiError):
        call(isolated, "admin/desk", user="reader")
    assert store.get(*manual.KEY) == original
    assert store.get("NEWS", "old") and store.get("ISSUE", "2026-12-18")
    run = manual.current(store, clock, "owner")
    with pytest.raises(ApiError):
        manual.advance(store, clock, "owner", date(2026, 12, 20))
    manual.advance(store, clock, "owner", date(2026, 12, 19))
    with pytest.raises(ApiError):
        manual.advance(store, clock, "owner", date(2026, 12, 19))
    with pytest.raises(ApiError):
        run.dashboard()
    assert call(isolated, "admin/desk")["manual_day"] == "2026-12-19"
    store.commit(dict(store.get(*manual.KEY), expires_at=1))
    with pytest.raises(ApiError):
        call(isolated, "v1/news")


def test_collection_freezes_inputs_not_decisions(isolated):
    from pjt03.daily.desk import minute
    from pjt03.operations.manual_collection import ARCHIVE, BULLETINS, freeze

    store, clock = isolated
    manual.start(store, clock, "owner")
    run = manual.current(store, clock, "owner")
    day = run.day
    revision = store.get("SETUP", "READY")["revision"]
    options = dict(setup_revision=revision, expires_at=run.marker["expires_at"] - 60)
    note = dict(
        ref="a",
        day=str(day),
        when=minute(day, 18, 3).isoformat(),
        title="test",
        url="https://example.org/",
        version="1",
    )
    groups = {k: [] for k in ARCHIVE | BULLETINS}
    groups["gcp"] = [note, note, dict(note, ref="b", when=minute(day, 18, 4).isoformat())]
    groups["durability"] = [dict(ref="old", day="2026-12-02"), dict(ref="ok", day=str(day))]
    with pytest.raises(ApiError):
        freeze(run, day + timedelta(days=1), groups, **options)
    with pytest.raises(ApiError):
        freeze(run, day, dict(groups, gcp=[dict(note, facts="private")]), **options)
    with pytest.raises(Conflict):
        freeze(run, day, groups, **dict(options, setup_revision=revision + 1))
    freeze(run, day, groups, **options)
    with pytest.raises(ApiError):
        freeze(run, day, groups, **options)
    desk = call(isolated, "admin/desk")
    (report,) = desk["collections"]
    assert report["day"] == str(day) == desk["manual_day"]
    assert [(s["count"], s["kept"]) for s in report["feeds"] if s["count"]] == [(2, 1), (3, 1)]
    assert "example.org" not in str(report)
    assert not desk["articles"] and "insights" not in desk
    assert call(isolated, "v1/news")["items"] == []
    assert manual.current(store, clock, "owner").desk().now() == minute(day, 18, 3)
    manual.advance(store, clock, "owner", day + timedelta(days=1))
    assert call(isolated, "admin/desk")["collections"] == [report]
