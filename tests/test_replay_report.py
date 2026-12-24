"""Development results are verified internally and never exposed as an operations report."""

import pytest
from test_bulletin_updates import edition as edition
from test_bulletin_updates import job as job
from test_bulletin_updates import register, rss
from test_early_operations import isolated as isolated
from test_operations import call
from test_operations import env as env

from pjt03.common.config import Hold, digest, encoded
from pjt03.daily.desk import minute
from pjt03.discovery import bulletins
from pjt03.operations.replay_report import DEADLINE, EDITION, ISSUES, PARTITION, report
from pjt03.reader.contract import ApiError

PATH = "admin/replay-report"


def setup(desk):
    b = register(desk, "workers")
    rights = b["bulletin_grants"]["workers"]
    desk.clock.at = minute(EDITION, 1)
    store = desk.store
    day = ISSUES[-1]
    evidence = bulletins.read("workers", rss())[0]
    pin = digest(encoded(dict(issue=day, name="workers", row=evidence)))
    payload = dict(
        kind="bulletin-estimate-v1",
        baseline="b" * 64,
        since="2026-12-01",
        rows=[{"issue": d, "72": {"a": 0}, "168": {"a": 1}} for d in ISSUES],
    )
    base = digest(encoded(payload))
    expires = dict(grant=desk.permit.grant, expires_at=DEADLINE)
    store.commit(dict(pk="REPLAY#SUPPLY", sk=base, **expires, **payload))

    def record(sk, **kw):
        return dict(pk=PARTITION, sk=sk, **expires, **kw)

    article = dict(title="検証用", summary="要約", explanation="解説", focus="private")
    body = dict(
        draft=dict(article=article, proof="secret"),
        rights=rights,
        source="workers",
        issue=day,
        evidence=evidence,
    )
    store.commit(
        record(
            "PLAN",
            baseline=base,
            issues=list(ISSUES[-4:]),
            keys=dict(workers=rights["key"]),
            pins=["1", "2", "3", pin],
        ),
        record("DAY#" + ISSUES[-3], state="DONE", report=dict(result="EXCLUDED")),
        record("DAY#" + ISSUES[-2], state="DONE", report=dict(result="NUMBER_MISMATCH")),
        record(
            "DAY#" + day,
            state="DONE",
            report=dict(result="REVIEW_REQUIRED"),
            source="workers",
            event=bulletins.identity(evidence),
        ),
        record("CANDIDATE#" + day, state="UNAPPROVED", body=body, checksum=digest(encoded(body))),
    )
    return store, desk.clock


def test_separate_owner_view_and_no_mutation(edition):
    desk, _ = edition
    env = setup(desk)
    for args in [{}, dict(user="reader"), dict(body={}), dict(query="day=2026-12-23")]:
        with pytest.raises(ApiError):
            call(env, PATH, **args)
    result = report(*env)
    assert result["until"] == DEADLINE and len(result["rows"]) == 23
    assert [r["status"] for r in result["rows"][-5:]] == [
        "skipped",
        "pending",
        "excluded",
        "held",
        "passed",
    ]
    assert result["rows"][-1]["draft"]["title"] == "検証用"
    assert "secret" not in str(result) and "private" not in str(result)
    assert not list(desk.store.query("NEWS", ""))
    desk.clock.at = minute(EDITION.replace(day=27), 7, 15)
    with pytest.raises(ApiError):
        report(*env)


@pytest.mark.parametrize(
    "case", ["expired", "grant", "withdrawn", "modified", "wrong_pin", "missing_plan"]
)
def test_fail_closed(edition, case):
    desk, _ = edition
    env = setup(desk)
    store = desk.store
    if case == "withdrawn":
        row = store.get("SETUP", "READY")
        row["bulletin_grants"].clear()
    elif case == "missing_plan":
        row = store.get(PARTITION, "PLAN")
        row["issues"] = []
    else:
        row = store.get(PARTITION, "CANDIDATE#" + ISSUES[-1])
        if case == "expired":
            row["expires_at"] = 1
        if case == "grant":
            row["grant"] = "old"
        if case == "modified":
            row["body"]["draft"]["article"]["title"] = "改変"
        if case == "wrong_pin":
            row["body"]["evidence"]["facts"] = ["他の根拠"]
            row["checksum"] = digest(encoded(row["body"]))
    store.commit(row)
    with pytest.raises(Hold):
        report(*env)


def test_multi_issue_merges_once_and_checks_identity(edition):
    from copy import deepcopy

    from pjt03.operations.replay_report import EXPANDED

    desk, _ = edition
    env = setup(desk)
    store = desk.store
    plan = store.get(PARTITION, "PLAN")
    base = store.get("REPLAY#SUPPLY", plan["baseline"])
    body = {k: base[k] for k in ("kind", "baseline", "since", "rows")}
    body["rows"][-1]["168"] = {"workers": 6}
    plan["baseline"] = digest(encoded(body))
    store.commit(
        dict(
            pk="REPLAY#SUPPLY",
            sk=plan["baseline"],
            grant=desk.permit.grant,
            expires_at=DEADLINE,
            **body,
        ),
        plan,
    )
    day = ISSUES[-1]
    candidate = deepcopy(store.get(PARTITION, "CANDIDATE#" + day))
    candidate.pop("revision")
    evidence = candidate["body"]["evidence"]
    evidence["checksum"] = "a" * 64
    evidence["url"] += "/second"
    event = bulletins.identity(evidence)
    candidate["checksum"] = digest(encoded(candidate["body"]))
    pin = digest(encoded(dict(issue=day, name="workers", row=evidence)))
    events = [event, "B", "C", "D", "E"]

    def row(sk, **kw):
        return dict(pk=EXPANDED, sk=sk, grant=desk.permit.grant, expires_at=DEADLINE, **kw)

    store.commit(
        row(
            "PLAN",
            previous=PARTITION,
            baseline=plan["baseline"],
            keys=plan["keys"],
            issues=[day] * 5,
            pins=[pin, "b", "c", "d", "e"],
            events=events,
        )
    )
    store.commit(dict(candidate, pk=EXPANDED, sk="CANDIDATE#000"))
    for i, reason in enumerate(["REVIEW_REQUIRED", "EXCLUDED", "NUMBER_MISMATCH", "DRAFT_LIMIT"]):
        store.commit(
            row(
                f"ITEM#{i:03d}",
                issue=day,
                event=events[i],
                source="workers",
                state="DONE",
                result=reason,
            )
        )
    last = report(*env)["rows"][-1]
    assert "draft" not in last
    counts = last["expanded"]
    assert len(counts.pop("drafts")) == 2
    assert counts == dict(tested=4, passed=2, excluded=1, held=1, pending=1, untried=1)
    more = store.get(EXPANDED, "PLAN")
    more["events"][1] = store.get(PARTITION, "DAY#" + day)["event"]
    store.commit(more)
    with pytest.raises(Hold):
        report(*env)


def prepare_review(desk):
    from test_owner_products import seed

    from pjt03.operations import products, retrospective

    env = setup(desk)
    store, clock = env
    seed(env)
    day = ISSUES[-1]
    slot = store.get(PARTITION, "CANDIDATE#" + day)
    draft = slot["body"]["draft"]
    draft["selection"] = dict(primary=6, related=[5], relation="実践", topic=None)
    draft["article"].update(focus="着眼点", discussion="議論")
    slot["checksum"] = digest(encoded(slot["body"]))
    store.commit(slot)
    original = store.get(products.PK, products.SK)
    with pytest.raises(Hold):
        retrospective.prepare(store, clock, original)
    store.commit(
        dict(
            pk=PARTITION,
            sk="DAY#" + ISSUES[-4],
            state="DONE",
            grant=desk.permit.grant,
            expires_at=DEADLINE,
            report=dict(result="EXCLUDED"),
        )
    )
    assert len(call(env, "admin/products/desk")["items"]) == 1
    row, copy, revision = retrospective.prepare(store, clock, original)
    store.commit(row, copy, active_grant=desk.permit.grant, setup_revision=revision)
    with pytest.raises(Hold):
        retrospective.prepare(store, clock, row)
    batch = call(env, "admin/products/desk")
    assert len(batch["items"]) == 2
    item = next(i for i in batch["items"] if i.get("retrospective"))
    assert item["q"] is None and item["facts"] and item["state"] == "READY"
    assert item["issue"] == day and item["until"] == DEADLINE
    assert "secret" not in str(item)
    assert not list(store.query("NEWS", ""))
    assert store.get(PARTITION, slot["sk"]) == slot
    return env, dict(id=item["id"], version=batch["version"], confirmed=True)


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_optional_review_is_fresh_and_individual(edition, action):
    from pjt03.operations import products

    desk, _ = edition
    env, ref = prepare_review(desk)
    reader = products.PublishedDesk(*env, desk.permit, "owner")
    assert not reader.listing()[0]
    path = "admin/products/decision"
    with pytest.raises(Hold):
        call(env, path, dict(ref, action=action, confirmed=False))
    with pytest.raises(ApiError):
        call(env, path, dict(ref, action=action), user="reader")
    call(env, path, dict(ref, action=action))
    with pytest.raises(Hold):
        call(env, path, dict(ref, action=action))
    if action == "approve":
        (card,) = call(env, "v1/news")["items"]
        detail = call(env, "v1/news/" + ref["id"])
        assert detail["kind"] == "article" and detail["article"] == card
        assert "question" not in detail and "facts" not in detail
        assert detail["sources"][0]["url"] and detail["commentary"]
        assert not call(env, "probe/news", user="probe")["items"]
        item = reader.detail(ref["id"])
        assert item["date"] == EDITION.isoformat() and item["announced"] < item["date"]
        assert item["question"] is None and "facts" not in item
        assert reader.listing(lecture_no="5")[0] == [item]
        assert call(env, "admin/products/read")["items"][0]["q"] is None
        with pytest.raises(ApiError):
            call(
                env,
                "admin/products/answer",
                dict(id=ref["id"], version=ref["version"] + 1, choice=0, reason=0),
            )
        call(env, path, dict(ref, version=ref["version"] + 1, action="withdraw"))
    assert not reader.listing()[0]
    assert not list(desk.store.query("NEWS", ""))


@pytest.mark.parametrize("case", ["expired", "revoked", "tampered", "owner"])
def test_replay_invalidated_without_hiding_other_features(edition, case):
    from test_bulletin_updates import remove

    from pjt03.operations import products, retrospective

    desk, _ = edition
    env, ref = prepare_review(desk)
    if case == "expired":
        desk.clock.at = minute(EDITION.replace(day=27), 7, 15)
    elif case == "revoked":
        remove(desk, "workers")
    else:
        side = desk.store.get(products.PK, retrospective.SK)
        if case == "tampered":
            side["copies"][ref["id"]]["article"]["title"] = "改変"
        else:
            side["owner"] = "wrong"
        desk.store.commit(side)
    assert len(call(env, "admin/products/desk")["items"]) == 1
    with pytest.raises(Hold):
        call(env, "admin/products/decision", dict(ref, action="approve"))


def test_archive_does_not_erase_features_or_affect_review_copies(edition):
    from pjt03.operations import products

    desk, _ = edition
    env, ref = prepare_review(desk)
    row = desk.store.get(products.PK, products.SK)
    key = next(iter(row["records"]))
    row["records"][key].update(state="PUBLISHED", at=desk.now().isoformat(), archived_at=1)
    desk.store.commit(row)
    review = call(env, "admin/products/desk")
    assert [i["id"] for i in review["items"]] == [ref["id"]]
    assert not call(env, "admin/products/read")["items"]
    assert not call(env, "v1/news")["items"]
    with pytest.raises(ApiError):
        call(env, "v1/news/" + key)
    with pytest.raises(Hold):
        call(
            env,
            "admin/products/decision",
            dict(id=key, action="withdraw", version=row["revision"], confirmed=True),
        )
    call(env, "admin/products/decision", dict(ref, version=review["version"], action="approve"))
    assert [i["entry_id"] for i in call(env, "v1/news")["items"]] == [ref["id"]]
    assert desk.store.get(products.PK, products.SK)["records"] == row["records"]


def test_rehearsal_uses_archived_copy_never_approves_or_reopens_papers(edition):
    from pjt03.operations import products
    from pjt03.operations.replay_report import EXPANDED

    desk, _ = edition
    env, ref = prepare_review(desk)
    store, clock = env
    url = "admin/products/rehearsal"
    with pytest.raises(ApiError):
        call(env, url)
    row = store.get(products.PK, products.SK)
    row["archived_retrospective"] = dict(archived_at=1, decisions=row.pop("retrospective"))
    for record in row["records"].values():
        record["archived_at"] = 1
    store.commit(row)
    with pytest.raises(ApiError):
        call(env, url)
    first = store.get(PARTITION, "PLAN")
    store.commit(
        dict(
            pk=EXPANDED,
            sk="PLAN",
            grant=desk.permit.grant,
            previous=PARTITION,
            baseline=first["baseline"],
            keys=first["keys"],
            expires_at=DEADLINE,
            events=["extra"],
            pins=["extra"],
            issues=[ISSUES[0]],
        ),
        dict(pk="NIGHT", sk=ISSUES[-1], state="DONE", grant=desk.permit.grant),
        dict(
            pk="NEWS",
            sk="paper",
            grant=desk.permit.grant,
            due=ISSUES[-1],
            ready_at=1,
            archived_at=2,
            item={"title": "never expose"},
        ),
    )
    result = call(env, url)
    days = result["days"]
    assert [d["issue"] for d in days] == list(ISSUES[-7:])
    assert days[0]["papers"] is None and days[-1]["papers"] == 1
    assert days[-1]["drafts"][0]["title"] == "検証用" and days[-1]["tested"] == 1
    assert "never expose" not in str(result) and "secret" not in str(result)
    assert not call(env, "admin/products/desk")["items"]
    assert store.get(products.PK, products.SK) == row
    for args in [dict(user="reader"), dict(body={}), dict(query="day=2026-12-15")]:
        with pytest.raises(ApiError):
            call(env, url, **args)
    with pytest.raises(Hold):
        call(env, "admin/products/decision", dict(ref, version=row["revision"], action="approve"))
    clock.at = minute(EDITION.replace(day=27), 7, 15)
    with pytest.raises(ApiError):
        call(env, url)
