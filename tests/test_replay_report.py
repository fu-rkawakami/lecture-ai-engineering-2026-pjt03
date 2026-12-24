"""The owner may read verified copies but cannot alter their status via this endpoint."""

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
from pjt03.operations.replay_report import DEADLINE, EDITION, ISSUES, PARTITION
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
    for args in [dict(user="reader"), dict(body={}), dict(query="day=2026-12-23")]:
        with pytest.raises(ApiError):
            call(env, PATH, **args)
    result = call(env, PATH)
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
        call(env, PATH)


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
        call(env, PATH)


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
    last = call(env, PATH)["rows"][-1]
    assert "draft" not in last
    counts = last["expanded"]
    assert len(counts.pop("drafts")) == 2
    assert counts == dict(tested=4, passed=2, excluded=1, held=1, pending=1, untried=1)
    more = store.get(EXPANDED, "PLAN")
    more["events"][1] = store.get(PARTITION, "DAY#" + day)["event"]
    store.commit(more)
    with pytest.raises(Hold):
        call(env, PATH)
