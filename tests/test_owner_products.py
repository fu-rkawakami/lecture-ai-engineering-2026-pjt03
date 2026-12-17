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
