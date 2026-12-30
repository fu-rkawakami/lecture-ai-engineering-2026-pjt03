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


@pytest.mark.parametrize(
    "action",
    [
        "approve",
        "reject",
        "revoked",
        "expired",
        "tampered",
        "unknown",
        "unsettled",
        "excluded",
        "restart",
        "orphan",
    ],
)
def test_manual_review_bound_to_one_session(edition, action):
    from datetime import timedelta

    from pjt03.operations import manual, manual_collection, manual_review

    desk, _ = edition
    env, old = prepare_review(desk)
    store, clock = env
    manual.start(store, clock, "owner")
    day = manual.START
    while day < EDITION - timedelta(days=2):
        day += timedelta(days=1)
        manual.advance(store, clock, "owner", day)

    def current():
        return manual.current(store, clock, "owner")

    raw = bulletins.read("workers", rss())[0]
    item = dict(
        ref=bulletins.identity(raw),
        version=digest(encoded(raw["facts"])),
        **{k: raw[k] for k in ("day", "when", "url", "title")},
    )
    groups = {k: [] for k in manual_collection.ARCHIVE | manual_collection.BULLETINS}
    groups["workers"] = [item]
    manual_collection.freeze(
        current(),
        day,
        groups,
        setup_revision=store.get("SETUP", "READY")["revision"],
        expires_at=DEADLINE,
    )
    # Completed reports from another run cannot supply even a byte of a new draft.
    with pytest.raises(Hold):
        manual_review.stage(current(), day)
    r = current()
    pk = manual_review.partition(r)
    issue = ISSUES[-1]
    original = store.get(PARTITION, "CANDIDATE#" + issue)["body"]
    original["draft"]["article"]["title"] = "新たに生成した原稿"
    checksum = digest(encoded(original))
    snap = store.get("OWNER_PRODUCTS", manual_collection._key(r, day))

    def rec(sk, **fields):
        return dict(pk=pk, sk=sk, grant=r.permit.grant, expires_at=DEADLINE, **fields)

    steps = {k: dict(micros=10) for k in ("initial_select", "initial_article", "initial_check")}
    if action == "excluded":
        steps = {"initial_select": dict(micros=10)}
    paid = len(steps) * 10
    store.commit(
        rec(
            "PLAN",
            run=r.marker["run_id"],
            version=r.marker["revision"],
            snapshot=digest(encoded(snap)),
            events=[item["ref"]],
            keys={"workers": original["rights"]["key"]},
            pins=[digest(encoded(dict(issue=issue, name="workers", row=raw)))],
            issues=[issue],
            filters={},
            limit=100,
        ),
        rec("COST", reserved=int(action == "unsettled"), spent=paid),
        rec(
            "ITEM#000",
            source="workers",
            issue=issue,
            event=item["ref"],
            reserved=0,
            spent=paid,
            decision=None if action == "excluded" else "fresh",
            candidate=checksum,
            state="DONE",
            result="EXCLUDED" if action == "excluded" else "REVIEW_REQUIRED",
            steps=steps,
        ),
        *(
            rec(
                "TRY#0#" + step,
                state="IN_FLIGHT" if action == "unknown" else "SETTLED",
                reserved=0,
                usage=u,
            )
            for step, u in steps.items()
        ),
    )
    if action != "excluded":
        store.commit(
            rec(
                "CANDIDATE#000",
                state="UNAPPROVED",
                body=original,
                checksum="tampered" if action == "tampered" else checksum,
            )
        )
    if action == "orphan":
        store.commit(rec("TRY#0#repair_check", state="IN_FLIGHT", reserved=5))
    if action in ("tampered", "unknown", "unsettled", "orphan"):
        with pytest.raises(Hold):
            manual_review.stage(current(), day)
        assert not manual_review.batch(current())["items"]
        return
    stats = manual_review.stage(current(), day)
    if action == "excluded":
        assert stats["staged"] == 0 and stats["reasons"] == [dict(label="選定で対象外", count=1)]
        assert not manual_review.batch(current())["items"]
        assert manual_collection.reports(current())[0]["review"] == stats
        return
    assert stats == dict(eligible=1, evaluated=1, selected=1, generated=1, staged=1, reasons=[])
    with pytest.raises(Hold):
        manual_review.stage(current(), day)

    def load():
        return call(env, "admin/products/desk")

    batch = load()
    (draft,) = batch["items"]
    assert draft["name"] == "新たに生成した原稿"
    assert draft["manual"] and draft["state"] == "READY" and draft["id"] != old["id"]
    assert draft["issue"] == "2026-12-24"
    path = "admin/products/decision"
    data = dict(id=draft["id"], version=batch["version"], action="approve", confirmed=True)
    for changed in (
        dict(version=1),
        dict(id=old["id"]),
        dict(confirmed=False),
        dict(action="publish"),
    ):
        with pytest.raises(Hold):
            call(env, path, dict(data, **changed))
    with pytest.raises(ApiError):
        call(env, path, data, user="reader")
    if action == "restart":
        manual_review.restart(current())
        fresh = current()
        assert fresh.day == day and not load()["items"]
        assert store.get("OWNER_PRODUCTS", manual_collection._key(fresh, day)) == snap
        assert manual_review.partition(fresh) != pk
        assert store.get(pk, "PLAN") and not store.get(manual_review.partition(fresh), "PLAN")
        assert "review" not in manual_collection.reports(fresh)[0]
        with pytest.raises(Hold):
            manual_review.stage(fresh, day)
        with pytest.raises(Hold):
            call(env, path, data)
        with pytest.raises(Hold):
            manual_review.restart(fresh)
        assert store.get("OWNER_PRODUCTS", manual_review._review_key(fresh, day))["copies"] == {}
        replacement_pk = manual_review.partition(fresh)
        # A new selection that excludes the same event cannot inherit the old draft.
        selected_only = dict(initial_select=dict(micros=10))
        store.commit(
            dict(
                rec("PLAN"),
                pk=replacement_pk,
                run=fresh.marker["run_id"],
                version=fresh.marker["revision"],
                snapshot=digest(encoded(snap)),
                events=[item["ref"]],
                pins=["other"],
                issues=[issue],
                filters={},
                limit=100,
            ),
            dict(rec("COST"), pk=replacement_pk, spent=10, reserved=0, passed=0),
            dict(
                rec("ITEM#000"),
                pk=replacement_pk,
                event=item["ref"],
                issue=issue,
                state="DONE",
                result="EXCLUDED",
                spent=10,
                reserved=0,
                steps=selected_only,
            ),
            dict(
                rec("TRY#0#initial_select"),
                pk=replacement_pk,
                state="SETTLED",
                reserved=0,
                usage=dict(micros=10),
            ),
        )
        assert manual_review.stage(fresh, day)["staged"] == 0
        assert not load()["items"]
        assert store.get(pk, "CANDIDATE#000")["checksum"] == checksum
        return
    if action == "revoked":
        store.commit(dict(store.get("SETUP", "READY"), bulletin_grants={}))
    elif action == "expired":
        clock.at = minute(EDITION + timedelta(days=2), 7, 15)
    else:
        assert call(env, path, dict(data, action=action))["ok"]
        with pytest.raises(Hold):
            manual_review.restart(current())
        expected = "APPROVED" if action == "approve" else "REJECTED"
        assert load()["items"][0]["state"] == expected
    with pytest.raises(Hold):
        call(env, path, data)
    assert call(env, "v1/news")["total"] == 0
    assert not list(store.query("NEWS", ""))
    assert current().day == day
    if action in ("expired", "revoked"):
        assert not load()["items"]
    manual.advance(store, clock, "owner", day + timedelta(days=1))
    news = call(env, "v1/news")
    if action != "approve":
        assert not load()["items"] and news["total"] == 0
        return
    assert news["today_count"] == news["total"] == 1 and news["status"] == "PUBLISHED"
    assert news["issue_day"] == "2026-12-24"
    assert news["items"][0]["entry_id"] == draft["id"]
    assert load()["items"][0]["state"] == "PUBLISHED"
    assert call(env, "admin/desk")["collections"][0]["published"] == 1
    detail = "v1/news/" + draft["id"]
    story = call(env, detail)
    assert story["article"]["title"] == draft["name"] and "facts" not in story
    with pytest.raises(ApiError):
        call(env, detail, user="reader")
    with pytest.raises(ApiError):
        manual.advance(store, clock, "owner", day + timedelta(days=1))
    manual.advance(store, clock, "owner", day + timedelta(days=2))
    assert call(env, "v1/news")["total"] == 1
    assert call(env, "v1/news", query="since=2026-12-25")["total"] == 0
    with pytest.raises(Hold):
        call(env, path, dict(data, action="withdraw"))
    assert call(env, path, dict(data, version=load()["version"], action="withdraw"))["ok"]
    assert not call(env, "v1/news")["items"]
    with pytest.raises(ApiError):
        call(env, detail)
    assert not list(store.query("NEWS", "")) and not list(store.query("ISSUE", ""))


def test_manual_match_requires_same_source_version():
    from pjt03.operations.manual_review import _same_version

    evidence = bulletins.read("workers", rss())[0]
    event = bulletins.identity(evidence)
    item = dict(
        ref=event,
        version=digest(encoded(evidence["facts"])),
        **{k: evidence[k] for k in ("day", "when", "url", "title")},
    )
    groups = dict(groups=dict(workers=dict(items=[item]), gcp=dict(items=[])))
    assert _same_version(groups, "workers", event, evidence)
    assert not _same_version(groups, "gcp", event, evidence)
    assert not _same_version(groups, "workers", "different", evidence)
    for k in ("day", "url", "when", "title", "facts"):
        assert not _same_version(groups, "workers", event, dict(evidence, **{k: "changed"}))


def test_frozen_shortlist_is_independent_of_past_outcomes():
    from pjt03.operations.manual_review import shortlist

    raw = bulletins.read("workers", rss())[0]
    sources = {
        name: [dict(raw, url=f"https://example.org/{name}/{i}") for i in range(10)]
        for name in ("workers", "gateway")
    }

    def item(r):
        return dict(
            ref=bulletins.identity(r),
            version=digest(encoded(r["facts"])),
            **{k: r[k] for k in ("when", "day", "title", "url")},
        )

    groups = {name: dict(items=list(map(item, rows))) for name, rows in sources.items()}
    groups.update(hf_hub=dict(items=[{}]), cloud=dict(items=[{}]))
    frozen = dict(day="2026-12-18", groups=groups)
    groups["workers"]["items"][0]["version"] = "older"
    prior = {groups["workers"]["items"][1]["ref"]}
    banned = groups["workers"]["items"][2]["url"]
    # A feed item first seen after collection is outside the test.
    sources["workers"].append(dict(raw, url="https://example.org/new"))
    selected, reasons = shortlist(frozen, sources, prior, lambda n, r: r["url"] != banned)
    assert [c["name"] for c in selected] == ["workers", "gateway"] * 7 + ["gateway"] * 3
    assert {c["issue"] for c in selected} == {"2026-12-19"}
    assert reasons == dict(version=1, prior=1, restricted=2, discovery=1, capacity=0)
    assert all(c["row"]["url"] not in {banned, "https://example.org/new"} for c in selected)
    for group in groups.values():
        group["items"].reverse()
    assert shortlist(frozen, sources, prior, lambda n, r: r["url"] != banned) == (selected, reasons)


@pytest.mark.parametrize("case", ["outside", "same", "conflict", "denied"])
def test_unrelated_or_repeated_feed_rows_cannot_stop_other_candidates(case):
    from pjt03.operations.manual_review import shortlist

    first = bulletins.read("workers", rss())[0]
    second = dict(first, url=first["url"] + "second")

    def frozen(r):
        return dict(
            ref=bulletins.identity(r),
            version=digest(encoded(r["facts"])),
            **{k: r[k] for k in ("day", "when", "title", "url")},
        )

    collected = dict(
        day="2026-12-18", groups={"workers": dict(items=[frozen(first), frozen(second)])}
    )
    rows = [first, second]
    if case == "outside":
        rows.extend([dict(first, url="https://example.org/unrelated")] * 2)
    elif case == "conflict":
        rows.append(dict(first, facts=["different"]))
    else:
        rows.append(dict(first, index=1))

    def permitted(name, row):
        return case != "denied" or "index" not in row

    for source in [rows, list(reversed(rows))]:
        picks, reasons = shortlist(collected, {"workers": source}, set(), permitted)
        assert second in [c["row"] for c in picks]
        assert len(picks) == (2 if case in {"outside", "same"} else 1)
        assert reasons.get("version", 0) == int(case == "conflict")
        assert reasons.get("restricted", 0) == int(case == "denied")


@pytest.mark.parametrize("count", [20, 21])
def test_manual_review_limit_is_for_the_whole_day(edition, count):
    from datetime import timedelta

    from test_bulletin_updates import URL

    from pjt03.operations import manual, manual_collection, manual_review

    desk, _ = edition
    (store, clock), _ = prepare_review(desk)
    manual.start(store, clock, "owner")
    day = manual.START
    while day < EDITION - timedelta(days=2):
        day += timedelta(days=1)
        manual.advance(store, clock, "owner", day)

    def current():
        return manual.current(store, clock, "owner")

    issue = ISSUES[-1]
    original = store.get(PARTITION, "CANDIDATE#" + issue)["body"]
    groups = {k: [] for k in manual_collection.ARCHIVE | manual_collection.BULLETINS}
    pk = manual_review.partition(current())
    meta = dict(pk=pk, grant=desk.permit.grant, expires_at=DEADLINE)
    pins, events = [], []
    for i in range(count):
        raw = bulletins.read("workers", rss(URL.replace("orchid", f"orchid-{i}")))[0]
        event = bulletins.identity(raw)
        events.append(event)
        pins.append(digest(encoded(dict(issue=issue, name="workers", row=raw))))
        groups["workers"].append(
            dict(
                ref=event,
                version=digest(encoded(raw["facts"])),
                **{k: raw[k] for k in ("day", "when", "url", "title")},
            )
        )
        steps = {k: dict(micros=1) for k in ("initial_select", "initial_article", "initial_check")}
        body = dict(original, evidence=raw)
        checksum = digest(encoded(body))
        store.commit(
            dict(
                meta,
                sk=f"ITEM#{i:03d}",
                state="DONE",
                result="REVIEW_REQUIRED",
                event=event,
                source="workers",
                issue=issue,
                steps=steps,
                decision="selected",
                candidate=checksum,
                reserved=0,
                spent=3,
            ),
            dict(meta, sk=f"CANDIDATE#{i:03d}", body=body, checksum=checksum, state="UNAPPROVED"),
            *(
                dict(meta, sk=f"TRY#{i}#{step}", state="SETTLED", reserved=0, usage=value)
                for step, value in steps.items()
            ),
        )
    manual_collection.freeze(
        current(),
        day,
        groups,
        setup_revision=store.get("SETUP", "READY")["revision"],
        expires_at=DEADLINE,
    )
    run = current()
    snap = store.get("OWNER_PRODUCTS", manual_collection._key(run, day))
    store.commit(
        dict(
            meta,
            sk="PLAN",
            run=run.marker["run_id"],
            version=run.marker["revision"],
            snapshot=digest(encoded(snap)),
            events=events,
            keys={"workers": original["rights"]["key"]},
            pins=pins,
            issues=[issue] * count,
            filters={},
            limit=100,
        ),
        dict(meta, sk="COST", passed=count, reserved=0, spent=3 * count),
    )
    if count == 21:
        with pytest.raises(Hold):
            manual_review.stage(run, day)
        assert not manual_review.batch(current())["items"]
        return
    assert manual_review.stage(run, day)["staged"] == 20
    batch = manual_review.batch(current())
    assert len(batch["items"]) == 20
    for item in batch["items"][:6]:
        r = current()
        manual_review.decide(
            r, dict(id=item["id"], version=r.marker["revision"], confirmed=True, action="approve")
        )
    batch = manual_review.batch(current())
    assert sum(i["state"] == "APPROVED" for i in batch["items"]) == 6
    env = (store, clock)
    assert call(env, "v1/news")["total"] == 0
    manual.advance(store, clock, "owner", day + timedelta(days=1))
    assert [r["entry_id"] for r in call(env, "v1/news")["items"]] == [
        i["id"] for i in batch["items"][:6]
    ]
    store.commit(dict(store.get("SETUP", "READY"), bulletin_grants={}))
    assert call(env, "v1/news")["total"] == 0
    assert not manual_review.batch(current())["items"]


def test_manual_detail_holds_do_not_count_as_evidence_failures():
    from pjt03.operations.manual_review import FILTERS, _reason

    assert FILTERS["outside_sample"] != FILTERS["restricted"]
    for steps in ({"initial_article": {}}, {"initial_check": {}, "repair_article": {}}):
        slot = dict(result="DETAIL_NOT_DISTINCT", decision="selected", steps=steps)
        assert _reason(slot) == "詳細が要約以下の長さ・要約の繰り返し"


@pytest.mark.parametrize("count, picked", [(41, 41), (100, 100), (101, 100)])
def test_manual_day_selection_limit(count, picked):
    from pjt03.operations import manual_review

    rows = [
        bulletins.read("workers", rss(bulletins.FEEDS["workers"][2] + f"example-{i}/"))[0]
        for i in range(count)
    ]
    items = [
        dict(
            ref=bulletins.identity(r),
            version=digest(encoded(r["facts"])),
            **{k: r[k] for k in ("title", "url", "when", "day")},
        )
        for r in rows
    ]
    frozen = dict(day="2026-12-23", groups={"workers": {"items": items}})
    selected, counts = manual_review.shortlist(frozen, {"workers": rows}, set(), lambda *_: True)
    assert len(selected) == picked
    assert counts["capacity"] == count - picked
