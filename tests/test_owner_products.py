import pytest
from test_early_operations import isolated as isolated
from test_operations import call
from test_operations import env as env

from pjt03.daily import early
from pjt03.editorial.selection import Hold
from pjt03.operations import products
from pjt03.reader.contract import ApiError

BASE = "admin/products/"
ITEM = dict(
    name="Demo",
    date="2026-12-14",
    route="架空の取得元",
    primary=6,
    sources={"架空の発表": "https://example.org/post"},
    article=dict(
        title="架空の製品", summary="要約", explanation="解説", focus="着眼点", discussion="問い"
    ),
    q=dict(
        topic="K06",
        situation="設問",
        choices=["あ", "い", "う"],
        reasons=["か", "き", "く"],
        answer=[1, 2],
        rationale="根拠",
        conditions=["さ", "し", "す"],
    ),
)


def seed(isolated):
    store, clock = isolated
    row = products.batch([ITEM], "owner", store.get("SETUP", "READY")["grant"], clock.now())
    store.commit(row)
    return dict(id=next(iter(row["records"])), version=1)


def test_question_as_feature_headline():
    item = dict(ITEM, article=dict(ITEM["article"], title="導入するなら何を見落としていないか"))
    with pytest.raises(Hold, match="HEADLINE_REVIEW"):
        products.batch([item], "owner", "one", early.START)


@pytest.mark.parametrize("state", ["READY", "PUBLISHED"])
def test_previous_headline_can_be_withdrawn_but_not_newly_approved(isolated, state):
    store, clock = isolated
    seed(isolated)
    row = store.get(products.PK, products.SK)
    rec = next(iter(row["records"].values()))
    rec["item"]["article"]["title"] = "この製品に乗り換えるべきか"
    key = products.digest(products.encoded(rec["item"]))
    rec.update(state=state, at=clock.now().isoformat())
    row["records"] = {key: rec}
    store.commit(row)
    ref = dict(id=key, version=row["revision"], confirmed=True)
    if state == "READY":
        with pytest.raises(Hold, match="HEADLINE_REVIEW"):
            call(isolated, BASE + "decision", dict(ref, action="approve"))
        assert call(isolated, BASE + "decision", dict(ref, action="reject"))["ok"]
    else:
        assert call(isolated, BASE + "read")["items"][0]["id"] == key
        assert call(isolated, BASE + "decision", dict(ref, action="withdraw"))["ok"]
    assert not call(isolated, BASE + "read")["items"]


def test_private_feature(isolated):
    ref = seed(isolated)
    store, _ = isolated
    assert call(isolated, BASE + "read")["items"] == []
    assert call(isolated, BASE + "desk")["items"][0]["state"] == "READY"
    for path in ("desk", "read"):
        with pytest.raises(ApiError):
            call(isolated, BASE + path, user="other")
    decision = dict(ref, action="approve", confirmed=True)
    with pytest.raises(ApiError):
        call(isolated, BASE + "decision", decision, user="other")
    with pytest.raises(Hold):
        call(isolated, BASE + "decision", dict(decision, confirmed=False))
    assert call(isolated, BASE + "decision", decision)["ok"]
    with pytest.raises(Hold):
        call(isolated, BASE + "decision", decision)
    desk = call(isolated, "admin/desk")
    assert desk["metrics"]["published"] == desk["insights"]["visible_total"] == 1
    day = next(d for d in desk["insights"]["days"] if d["day"] == str(isolated[1].now().date()))
    assert day["visible"] == day["features"] == 1 and day["published"] is None
    article = call(isolated, BASE + "read")["items"][0]
    assert article["date"] == ITEM["date"]
    assert article["listed"] == isolated[1].now().astimezone(early.JST).date().isoformat()
    assert set(article["article"]) == {"title", "summary"}
    assert set(article["q"]) == {"choices", "reasons", "situation"}
    answer = dict(ref, version=2, choice=1, reason=0)
    for value in (True, -1, 3, "1"):
        with pytest.raises(Hold):
            call(isolated, BASE + "answer", dict(answer, choice=value))
    grade = call(isolated, BASE + "answer", answer)
    assert grade["choice"] and not grade["reason"]
    assert call(isolated, BASE + "decision", dict(decision, version=2, action="withdraw"))["ok"]
    assert call(isolated, "admin/desk")["insights"]["visible_total"] == 0
    assert not call(isolated, BASE + "read")["items"]
    with pytest.raises(ApiError):
        call(isolated, BASE + "answer", dict(answer, version=3))
    assert not list(store.query("NEWS", "")) and not list(store.query("ISSUE", ""))


def test_reject_tamper_expiry(isolated):
    ref = seed(isolated)
    store, clock = isolated
    call(isolated, BASE + "decision", dict(ref, action="reject", confirmed=True))
    with pytest.raises(Hold):
        call(isolated, BASE + "decision", dict(ref, version=2, action="approve", confirmed=True))
    row = store.get(products.PK, products.SK)
    row["records"][ref["id"]]["item"]["article"]["title"] = "差し替え"
    store.commit(row)
    with pytest.raises(Hold):
        call(isolated, BASE + "desk")
    assert early.STOP.isoformat() == "2026-12-28T00:00:00+09:00"
    clock.at = early.STOP
    with pytest.raises(ApiError):
        call(isolated, BASE + "desk")


def test_no_daily(env):
    with pytest.raises(ApiError):
        call(env, BASE + "desk")
    with pytest.raises(Hold):
        products.batch([ITEM, ITEM], "owner", "one", early.START)


def test_owner_body_is_versioned_and_hidden_until_approval(isolated):
    store, clock = isolated
    body = dict(detail="分類の仕組み", example="架空の場面", significance="試す際の注意点")
    item = dict(ITEM, article=dict(ITEM["article"], **body))
    padded = dict(item, article=dict(item["article"], detail="あ" * 300 + " "))
    with pytest.raises(Hold):
        products.validate(padded, clock.now().date())
    row = products.batch([item], "owner", store.get("SETUP", "READY")["grant"], clock.now())
    store.commit(row)
    decision = dict(id=next(iter(row["records"])), version=1, action="approve", confirmed=True)
    assert not call(isolated, BASE + "read")["items"]
    with pytest.raises(Hold):
        call(
            isolated, BASE + "decision", dict(decision, id=products.digest(products.encoded(ITEM)))
        )
    assert call(isolated, BASE + "decision", decision)["ok"]
    entry = call(isolated, BASE + "read")["items"][0]
    assert entry["body"] == body
    assert set(entry["article"]) == {"title", "summary"}
    assert "answer" not in entry["q"]


def test_an_owner_feature_says_nothing_about_the_articles_of_the_morning(isolated):
    """It joins the same list on the same day. No issue ever names it."""
    store, clock = isolated
    ref, today = seed(isolated), clock.now().astimezone(early.JST).date().isoformat()
    grant = store.get("SETUP", "READY")["grant"]
    store.commit(
        dict(pk="ISSUE", sk=today, grant=grant, ids=[], pending=0, partial=False),
        dict(pk="NIGHT", sk=today, grant=grant, state="DONE", received=0),
    )
    for action, version, visible in [("approve", 1, 1), ("withdraw", 2, 0)]:
        decision = dict(ref, version=version, action=action, confirmed=True)
        assert call(isolated, BASE + "decision", decision)["ok"]
        day = next(d for d in call(isolated, "admin/desk")["insights"]["days"] if d["day"] == today)
        assert day["visible"] == day["features"] == visible
        assert (day["published"], day["publication_integrity"]) == (0, None)
        assert "zero_reason" in day


def test_owner_uses_common_news_and_practice(isolated):
    ref = seed(isolated)
    key = ref["id"]
    path = "v1/news/" + key
    assert not call(isolated, "v1/news")["items"]
    with pytest.raises(ApiError):
        call(isolated, path)
    call(isolated, BASE + "decision", dict(ref, action="approve", confirmed=True))
    (card,) = call(isolated, "v1/news")["items"]
    assert card["news_kind"] == "product" and card["announced"] == ITEM["date"]
    assert not call(isolated, "v1/news", query="q=absent")["items"]
    assert not call(isolated, "v1/news", query="lecture_no=3")["items"]
    assert not call(isolated, "probe/news", user="probe")["items"]
    with pytest.raises(ApiError):
        call(isolated, path, user="other")
    detail = call(isolated, path)
    assert detail["article"] == card and "solution" not in detail
    assert detail["sources"][0]["url"] == next(iter(ITEM["sources"].values()))
    q = detail["question"]
    answer_path = "v1/practice/" + q["question_id"] + "/answers"
    sub = dict(
        entry_id=key,
        entry_version=card["entry_version"],
        question_version=q["question_version"],
        operation_id=detail["operation"]["operation_id"],
        choice=0,
        reason=1,
    )
    assert call(isolated, answer_path, sub)["solution"]["rationale"] == ITEM["q"]["rationale"]
    call(isolated, BASE + "decision", dict(ref, version=2, action="withdraw", confirmed=True))
    assert not call(isolated, "v1/news")["items"]
    for endpoint, body in ((path, None), (answer_path, sub)):
        with pytest.raises(ApiError):
            call(isolated, endpoint, body)


@pytest.mark.parametrize("boundary", ["feature", "paper"])
def test_mixed_cursor_keeps_later_stories_after_withdrawal(isolated, monkeypatch, boundary):
    store, clock = isolated
    ref = seed(isolated)
    call(isolated, BASE + "decision", dict(ref, action="approve", confirmed=True))
    clock.advance(86400)
    today = clock.now().astimezone(early.JST).date().isoformat()
    count = 19 if boundary == "feature" else 20
    regular = [
        dict(
            id=f"{i:064x}",
            version=1,
            news_kind="paper",
            date=day,
            title="架空",
            summary="例",
            primary=4,
            related=[],
        )
        for i, day in enumerate([today] * count + ["2026-12-15"])
    ]
    ids = [r["id"] for r in regular]
    monkeypatch.setattr(products.Desk, "listing", lambda self, *a, **kw: (regular, ""))

    def fake_detail(self, key):
        return next(r for r in regular if r["id"] == key)

    monkeypatch.setattr(products.Desk, "detail", fake_detail)
    monkeypatch.setattr(
        products.Desk, "issue_order", lambda self: {today: ids[:-1], "2026-12-15": ids[-1:]}
    )
    first = call(isolated, "v1/news")
    assert len(first["items"]) == 20 and first["next_cursor"]
    expected = [ids[-1]]
    if boundary == "feature":
        assert first["items"][-1]["entry_id"] == ref["id"]
        call(isolated, BASE + "decision", dict(ref, version=2, action="withdraw", confirmed=True))
    else:
        regular.pop(19)
        expected.insert(0, ref["id"])
    rest = call(isolated, "v1/news", query="cursor=" + first["next_cursor"])
    assert [r["entry_id"] for r in rest["items"]] == expected


def test_private_version_is_per_article_and_invalid_grant_preserves_papers(isolated, monkeypatch):
    store, clock = isolated
    other = dict(ITEM, name="Second", sources={"発表": "https://example.org/second"})
    row = products.batch([ITEM, other], "owner", store.get("SETUP", "READY")["grant"], clock.now())
    store.commit(row)
    one, two = row["records"]
    call(isolated, BASE + "decision", dict(id=one, version=1, action="approve", confirmed=True))
    before = call(isolated, "v1/news/" + one)
    assert "answer" not in before["question"]["challenge"] and "rationale" not in before
    assert call(isolated, "v1/news")["today_count"] == 0
    call(isolated, BASE + "decision", dict(id=two, version=2, action="approve", confirmed=True))
    after = call(isolated, "v1/news/" + one)
    assert after["article"] == before["article"] and after["question"] == before["question"]
    row = store.get(products.PK, products.SK)
    row["grant"] = "revoked"
    store.commit(row)
    paper = dict(
        id="a" * 64,
        version=1,
        news_kind="paper",
        date="2026-12-16",
        title="論文",
        summary="例",
        primary=4,
        related=[],
    )
    monkeypatch.setattr(products.Desk, "listing", lambda self, *a, **kw: ([paper], ""))

    def fake_detail(self, key):
        return paper

    monkeypatch.setattr(products.Desk, "detail", fake_detail)
    assert [r["entry_id"] for r in call(isolated, "v1/news")["items"]] == [paper["id"]]


def test_archive_hides_feature_without_erasing_records(isolated):
    store, clock = isolated
    other = dict(ITEM, name="Second", sources={"発表": "https://example.org/second"})
    row = products.batch([ITEM, other], "owner", store.get("SETUP", "READY")["grant"], clock.now())
    store.commit(row)
    archived_key, active_key = list(row["records"])
    row["records"][archived_key].update(
        state="PUBLISHED", at=clock.now().isoformat(), archived_at=1
    )
    store.commit(row)
    desk = call(isolated, BASE + "desk")
    assert [i["id"] for i in desk["items"]] == [active_key]
    assert not call(isolated, BASE + "read")["items"]
    assert not call(isolated, "v1/news")["items"]
    with pytest.raises(ApiError):
        call(isolated, "v1/news/" + archived_key)
    with pytest.raises(Hold):
        call(
            isolated,
            BASE + "decision",
            dict(id=archived_key, action="withdraw", version=row["revision"], confirmed=True),
        )
    call(
        isolated,
        BASE + "decision",
        dict(id=active_key, version=desk["version"], action="approve", confirmed=True),
    )
    assert [i["entry_id"] for i in call(isolated, "v1/news")["items"]] == [active_key]
    stored = store.get(products.PK, products.SK)["records"]
    assert stored[archived_key] == row["records"][archived_key]
    assert stored[archived_key]["archived_at"] == 1
