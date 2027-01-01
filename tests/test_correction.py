import json
import uuid
from datetime import datetime

import pytest
from manual_case import RUN, begin, current, inputs
from test_admin_openapi import contract as contract
from test_operations import call, wake
from test_release_edit import desk, edit, save
from test_release_edit import env as env
from test_release_edit import isolated as isolated
from test_release_edit import review as review

from pjt03.adapters import models
from pjt03.common.config import Hold, digest, encoded
from pjt03.discovery.search import SearchPolicy
from pjt03.operations.api import ApiError
from pjt03.operations.owner_window import CURRENT

PROPOSALS, REVISIONS = "admin/release/proposals", "admin/release/revisions"


@pytest.fixture(autouse=True)
def check_desk(contract, isolated):
    yield
    contract.validate(desk(isolated))


def article(isolated):
    (item,) = desk(isolated)["articles"]
    return item


def pbody(item, k=None):
    return dict(id=item["id"], version=item["version"], idempotency_key=k or str(uuid.uuid4()))


def rbody(item, pset, decision="accept", instruction=""):
    decs = [dict(proposal_id=p["proposal_id"], decision=decision) for p in pset["items"]]
    return pbody(item) | dict(proposal_set_id=pset["id"], decisions=decs, instruction=instruction)


def revised_title(item):
    return "検索の正答率が向上。" + item["title"].split("。", 1)[1]


def mock_send(monkeypatch, review, title, override=None):
    _, calls, _, _, send = review

    def wrapped(route, instruction, data, max_outputs, *, api_key, **kwargs):
        payload = json.loads(data)
        reply = send(route, instruction, data, max_outputs, api_key=api_key, **kwargs)
        stage = calls[-1]
        if stage == "check":
            assert "instruction" not in payload and "proposals" not in payload
            return reply
        if stage == "article" and {"selection", "correction"} <= payload.keys():
            after = "検索の正答率が向上。"
            chg = dict(field="title", position=1, after=after, fact_indices=[0])
            body = {"changes": [chg]} if override is None else override
            text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
            return models.WireReply(200, dict(text=text))
        return reply

    monkeypatch.setattr(models, "send_once", wrapped)


def step(isolated):
    isolated[1].advance(900)
    wake(isolated)
    return article(isolated)


def err(isolated, path, body, status, code=None, **kw):
    with pytest.raises(ApiError) as exc:
        call(isolated, path, body, **kw)
    assert exc.value.status == status and (code is None or exc.value.code == code)


def propose(isolated, review, monkeypatch, item=None, override=None, wait=True):
    item, calls = item or article(isolated), review[1]
    mock_send(monkeypatch, review, item["title"], override=override)
    before, req = calls[:], pbody(item)
    resp = call(isolated, PROPOSALS, req)
    assert resp == dict(id=item["id"], version=resp["version"], outcome="queued", phase="PROPOSING")
    assert resp["version"] >= item["version"] and calls == before
    return req, resp, step(isolated) if wait else article(isolated)


def test_success_history_and_replay(isolated, review, monkeypatch, contract):
    item, calls = review[0], review[1]
    before = calls[:]
    assert article(isolated) == item and calls == before
    req, resp, busy = propose(isolated, review, monkeypatch, item, wait=False)
    contract.validate(desk(isolated))
    bc = busy["correction"]
    assert (bc["phase"], bc["blocked_reason"]) == ("PROPOSING", "IN_PROGRESS")
    assert bc["proposal_set"]["state"] == "PROPOSING"
    err(isolated, PROPOSALS, pbody(busy), 409, "IN_PROGRESS")
    with pytest.raises(Hold):
        edit(isolated, busy, title=item["title"].removesuffix("の検証"))
    cur = step(isolated)
    contract.validate(desk(isolated))
    cc, pset = cur["correction"], cur["correction"]["proposal_set"]
    assert calls != before and (cc["phase"], cc["proposal_count"]) == ("IDLE", 1)
    assert pset["state"] == "READY_TO_REVIEW" and pset["items"]
    assert call(isolated, PROPOSALS, req) == resp
    err(isolated, PROPOSALS, req | {"version": req["version"] + 1}, 409, "IDEMPOTENCY_CONFLICT")
    before, rreq = calls[:], rbody(cur, pset)
    assert article(isolated) == cur and calls == before
    rresp = call(isolated, REVISIONS, rreq)
    assert rresp == dict(id=cur["id"], version=rresp["version"], outcome="queued", phase="RECHECK")
    pending = article(isolated)
    contract.validate(desk(isolated))
    pc = pending["correction"]
    assert calls == before and (pc["phase"], pc["blocked_reason"]) == ("RECHECK", "IN_PROGRESS")
    assert pc["proposal_set"] is None
    err(isolated, REVISIONS, rbody(pending, pset), 409, "IN_PROGRESS")
    passed = step(isolated)
    assert "check" in calls[len(before) :] and passed["state"] == "READY"
    assert passed["id"] != item["id"] and passed["title"] == revised_title(item)
    contract.validate(desk(isolated))
    hist = passed["correction"]["last_revision"]
    assert not call(isolated, "v1/news")["items"]
    assert passed["release_hold"] is False
    assert passed["correction"]["previous_hold_id"] == item["id"]
    assert hist["proposal_set_id"] == pset["id"] and hist["base_version"] == item["version"]
    assert hist["revised_version"] >= hist["base_version"]
    assert hist["prior_body"]["title"] == item["title"] and hist["decisions"] == rreq["decisions"]
    assert hist["instruction"] == "" and hist["proposals"] and hist["comparison"]
    assert call(isolated, REVISIONS, rreq) == rresp
    with pytest.raises(Hold):
        save(isolated, item, "approve")
    save(isolated, passed, "approve")


def test_skip_unchanged_and_window(isolated, review, monkeypatch):
    item, calls = review[0], review[1]
    _, _, cur = propose(isolated, review, monkeypatch, item)
    before, rreq = calls[:], rbody(cur, cur["correction"]["proposal_set"], decision="skip")
    rresp = call(isolated, REVISIONS, rreq)
    assert rresp == dict(id=cur["id"], version=rresp["version"], outcome="unchanged")
    assert calls == before and article(isolated)["correction"]["manual_count"] == 0
    assert call(isolated, REVISIONS, rreq) == rresp
    err(isolated, REVISIONS, rreq | {"instruction": "見出し"}, 409, "IDEMPOTENCY_CONFLICT")
    step(isolated)
    assert calls == before
    isolated[1].at = datetime.fromisoformat(cur["correction"]["edit_until"])
    err(isolated, PROPOSALS, pbody(cur), 409, "WINDOW_CLOSED")


def test_direct_edit_invalidates_proposal(isolated, review, monkeypatch):
    item, fail_send = review[0], models.send_once
    _, _, cur = propose(isolated, review, monkeypatch, item)
    pset = cur["correction"]["proposal_set"]
    monkeypatch.setattr(models, "send_once", fail_send)
    edit(isolated, cur, title=item["title"].removesuffix("の検証"))
    after = step(isolated)
    assert after["state"] == "HELD" and after["correction"]["proposal_set"] is None
    err(isolated, REVISIONS, rbody(after, pset), 409, "PROPOSAL_SET_INVALID")


def test_invalid_inputs_auth_and_conflicts(isolated, review, monkeypatch):
    item = review[0]
    with pytest.raises(ApiError) as exc:
        call(isolated, PROPOSALS, pbody(item), user="probe")
    assert exc.value.status in (401, 403)
    bad_p = [{"id": "bad"}, {"id": "0" * 63 + "A"}, {"version": 0}, {"idempotency_key": "bad"}]
    for bad in [*bad_p, {"extra": 1}]:
        err(isolated, PROPOSALS, pbody(item) | bad, 400, "INVALID_INPUT")
    err(isolated, PROPOSALS, pbody(item) | {"version": 99}, 409, "REVISION_MISMATCH")
    _, _, cur = propose(isolated, review, monkeypatch, item)
    pset = cur["correction"]["proposal_set"]
    pid, base = pset["items"][0]["proposal_id"], rbody(cur, pset)
    dec = dict(proposal_id=pid, decision="accept")
    bad_r = [{"proposal_set_id": "bad"}, {"decisions": []}, {"decisions": [dec, dec]}, {"extra": 1}]
    bad_r += [{"decisions": [dict(proposal_id="0" * 64, decision="accept")]}]
    bad_r += [{"decisions": [dict(proposal_id=pid, decision="maybe")]}]
    for bad in bad_r:
        err(isolated, REVISIONS, base | bad, 400, "INVALID_INPUT")
    err(isolated, REVISIONS, base | {"instruction": "あ" * 301}, 400, "INVALID_INSTRUCTION")
    err(isolated, REVISIONS, base | {"proposal_set_id": "f" * 64}, 409, "PROPOSAL_SET_INVALID")


def test_invalid_model_and_limits(isolated, review, monkeypatch):
    item = review[0]
    _, _, cur = propose(isolated, review, monkeypatch, item, override="not json")
    cc = cur["correction"]
    assert cur["state"] == "HELD" and cur["title"] == item["title"]
    assert (cc["phase"], cc["proposal_count"], cc["proposal_set"]["state"]) == ("IDLE", 1, "FAILED")
    _, _, cur = propose(isolated, review, monkeypatch, cur)
    mock_send(monkeypatch, review, item["title"], override="not json")
    call(
        isolated, REVISIONS, rbody(cur, cur["correction"]["proposal_set"], instruction="対象を明記")
    )
    after = step(isolated)
    ac = after["correction"]
    assert after["state"] == "HELD" and after["title"] == item["title"]
    assert (ac["manual_count"], ac["proposal_set"]) == (1, None)
    assert ac["revision_error_code"] in {"GENERATION_FAILED", "VALIDATION_FAILED"}
    _, _, cur = propose(isolated, review, monkeypatch, after)
    assert cur["correction"]["proposal_count"] == 3
    err(isolated, PROPOSALS, pbody(cur), 409, "PROPOSAL_LIMIT")


def test_recheck_limit(isolated, review):
    item = review[0]
    alt, cur = item["title"].removesuffix("の検証"), item
    for title in (alt, item["title"], alt):
        edit(isolated, cur, title=title)
        cur = step(isolated)
    assert cur["correction"]["manual_count"] == 3 and cur["correction"]["blocked_reason"]
    err(isolated, PROPOSALS, pbody(cur), 409, "RECHECK_LIMIT")
    with pytest.raises(Hold):
        edit(isolated, cur, title=item["title"])


def test_http_receipt_and_origin(isolated, review, monkeypatch):
    from pjt03.operations import api

    store, clock = isolated
    _, _, copy_evidence = hold_in_a_run(isolated, monkeypatch)
    copy_evidence()
    item = article(isolated)
    monkeypatch.setenv("LOGIN", "https://login.example.test")
    monkeypatch.setattr(api, "client", lambda _: store.client)
    monkeypatch.setattr(api, "Clock", lambda: clock)
    event = dict(
        requestContext=dict(
            apiId="example001",
            domainName="example.test",
            http={"method": "POST"},
            authorizer={
                "jwt": {
                    "claims": dict(
                        sub="owner",
                        token_use="access",
                        client_id="client",
                        iss="issuer",
                        scope="openid",
                    )
                }
            },
        ),
        headers={
            "content-type": "application/json",
            "origin": "https://other.example.test",
            "x-manual-run": RUN,
        },
        rawPath="/api/" + PROPOSALS,
        body=json.dumps(pbody(item)),
    )
    assert api.admin(event, None)["statusCode"] == 403
    event["headers"]["origin"] = "https://example.test"
    first = api.admin(event, None)
    assert first["statusCode"] == 202
    assert json.loads(first["body"])["phase"] == "PROPOSING"
    assert api.admin(event, None) == first
    event["body"] = "{}"
    assert api.admin(event, None)["statusCode"] == 400


def test_readonly_manual_routing(isolated):
    from datetime import timedelta

    from test_early_discovery import services

    with pytest.MonkeyPatch.context() as patch:
        services(isolated, patch, empty=True)
        base, clock = isolated
        clock.at += timedelta(days=8)
        begin(isolated, patch)
        marker = base.get(*CURRENT)
        for path in (PROPOSALS, REVISIONS):
            err(isolated, path, {}, 400, "INVALID_INPUT")
        err(isolated, PROPOSALS, pbody({"id": "d" * 64, "version": 1}), 409, "REVISION_MISMATCH")
        assert base.get(*CURRENT) == marker
        assert not list(base.query("CACHE", "CORRECTION_RECEIPT#"))


def test_rewrite_resumes_check_without_regeneration(isolated, review, monkeypatch, contract):
    from pjt03.daily.calls import Pause
    from pjt03.operations import runtime

    _, _, cur = propose(isolated, review, monkeypatch)
    req = rbody(cur, cur["correction"]["proposal_set"], instruction="読者に対象を明示")
    calls = review[1]
    before = calls[:]
    call(isolated, REVISIONS, req)
    with monkeypatch.context() as patch:
        credential = runtime.credential

        def unavailable(provider):
            if provider == "openai":
                raise Pause("MISSING_KEY")
            return credential(provider)

        patch.setattr(runtime, "credential", unavailable)
        pending = step(isolated)
    contract.validate(desk(isolated))
    assert pending["title"] == cur["title"]
    assert pending["correction"]["phase"] == "PAUSED"
    assert calls == before + ["article"]
    done = step(isolated)
    assert done["state"] == "READY"
    assert calls == before + ["article", "check"]
    assert done["correction"]["manual_count"] == 1
    assert done["correction"]["last_revision"]["instruction"] == req["instruction"]
    assert req["instruction"] not in json.dumps(
        isolated[0].get("NEWS", done["id"]), ensure_ascii=False
    )


def test_hold_has_new_text_and_revised_evidence(isolated, review, monkeypatch):
    fail_check = models.send_once
    _, _, cur = propose(isolated, review, monkeypatch)
    req = rbody(cur, cur["correction"]["proposal_set"])
    call(isolated, REVISIONS, req)
    monkeypatch.setattr(models, "send_once", fail_check)
    held = step(isolated)
    assert held["state"] == "HELD" and held["id"] == cur["id"]
    assert held["title"] == revised_title(cur)
    assert held["version"] > cur["version"]
    assert (
        held["findings"]
        and held["correction"]["last_revision"]["prior_body"]["title"] == cur["title"]
    )
    assert held["correction"]["proposal_set"] is None
    assert not call(isolated, "v1/news")["items"]


def test_full_queue_before_proposal_does_not_send(isolated, review, monkeypatch):
    from pjt03.operations import release_edit

    item, calls = review[:2]
    before = calls[:]
    _, _, busy = propose(isolated, review, monkeypatch, wait=False)
    with monkeypatch.context() as patch:
        patch.setattr(release_edit, "occupied", lambda *_: 99)
        assert step(isolated)["version"] == busy["version"]
        assert calls == before
    assert step(isolated)["correction"]["proposal_set"]["state"] == "READY_TO_REVIEW"
    assert calls == before + ["article"]


def test_partial_accept_keeps_skips_and_exact_sentence_boundaries():
    from pjt03.editorial.checks import Article
    from pjt03.operations import correction_text as text

    draft = Article("評価の前提", "一つ目。二つ目。", "解説", "着眼点", "問い")
    finding = dict(field="summary", category="不足", position=1, reason="")
    targets = text.targets(
        draft, [finding, dict(finding, reason="根拠不足"), dict(finding, position=2)]
    )
    assert len(targets) == 2 and targets[0]["reason"] == "根拠不足"
    a = dict(field="summary", position=1, after="最初の説明。", fact_indices=[0])
    b = dict(a, position=2, after="次の説明。")
    items = text.proposals(targets, dict(changes=[b, a]), "a" * 64, 1)
    decisions = [
        dict(proposal_id=p["proposal_id"], decision=d)
        for p, d in zip(items, ("accept", "skip"), strict=True)
    ]
    selected = text.selected(items, decisions, "要約を短く")
    assert text.apply_changes(draft, selected)["summary"] == "最初の説明。二つ目。"
    decisions[0]["decision"] = "skip"
    assert not text.selected(items, decisions, "")
    (only,) = text.selected(items, decisions, "要約の第２文を短くしてください")
    assert only["position"] == 2 and "after" not in only
    for instruction in (
        "短く",
        "要約の第1文は変えず、要約の第2文を直す",
        "要約の第1文は変えるな。要約の第2文を短く",
        "要約の第1文は据え置き",
        "要約の第1文は現状通り。要約の第2文を直す",
        "要約の第1文と第3文",
        "要約の第1文と見出しの第1文",
    ):
        with pytest.raises(Hold, match="TARGET_AMBIGUOUS"):
            text.selected(items, decisions, instruction)
    for bad in (
        dict(a, position=True),
        dict(a, field="title"),
        dict(a, fact_indices=[True]),
        dict(a, fact_indices=[1]),
        dict(a, fact_indices=[0, 0]),
        dict(a, position=2),
        dict(a, after="一つ目。"),
    ):
        with pytest.raises(Hold):
            text.proposals(targets, dict(changes=[bad, b]), "a" * 64, 1)
    for bad in (
        dict(items[0], before="元稿が異なる。"),
        dict(items[0], after="二つ。別の文。"),
        dict(items[0], after="境界を削除"),
    ):
        with pytest.raises(Hold):
            text.apply_changes(draft, [bad])


def test_skip_with_ambiguous_instruction_preserves_text(isolated, review, monkeypatch):
    _, _, cur = propose(isolated, review, monkeypatch)
    req = rbody(cur, cur["correction"]["proposal_set"], "skip", "もっと短く")
    before = review[1][:]
    call(isolated, REVISIONS, req)
    result = step(isolated)
    assert result["title"] == cur["title"] and review[1] == before
    assert result["correction"]["revision_error_code"] == "TARGET_AMBIGUOUS"
    assert result["correction"]["manual_count"] == 1


def test_queued_grant_revoked_before_worker(isolated, review, monkeypatch):
    base, clock = isolated
    propose(isolated, review, monkeypatch, wait=False)
    before = review[1][:]
    binding = base.get("SETUP", "READY")
    binding["release_grants"].clear()
    base.commit(binding)
    assert not desk(isolated)["articles"]
    clock.advance(900)
    wake(isolated)
    assert review[1] == before and not list(base.query("NEWS", ""))


def hold_in_a_run(isolated, monkeypatch):
    """Copy the held draft into a manual run. Its evidence is copied apart."""
    from datetime import timedelta

    from pjt03.operations import discovery, release_edit, shared_run

    base, clock = isolated
    at = clock.at
    clock.at += timedelta(days=7)
    shared_run.move(begin(isolated, monkeypatch, day=at.date()), at)
    scoped, _, _ = shared_run.session(current(isolated))
    (entry,) = base.query("CACHE", release_edit.PREFIX)
    due = entry["draft"]["due"]
    binding, old = scoped.get("SETUP", "READY"), base.get("SETUP", "READY")
    records = [entry, base.get("NIGHT", due), base.get(discovery.BOARD, due)]
    evidence = [base.get("EVIDENCE#" + due, entry["draft"]["sk"])]
    for route in entry["draft"]["release"]["rights"]["routes"]:
        for prefix in ("HIT#", "RUN#"):
            evidence.extend(base.query(f"DISCOVERY#{due}#{route}", prefix))
    # The same facts under the permission of this run. The draft was found by a web search, which
    # a run cannot register, so its plan is written here. Nothing is searched.
    plan = dict(old["discovery_plan"], until=None)
    binding.update(
        discovery_plan=plan,
        web_search=SearchPolicy(131072, None, True).fingerprint,
        discovery={p.route: p.fingerprint for p in discovery._policies(plan)},
    )
    text = json.dumps([records, evidence])
    for before, after in (
        (old["grant"], binding["grant"]),
        (digest(encoded(old["discovery_plan"])), digest(encoded(binding["discovery_plan"]))),
        *((old["discovery"][route], now) for route, now in binding["discovery"].items()),
    ):
        text = text.replace(before, after)
    records, evidence = json.loads(text)
    for record in records + evidence:
        record.pop("revision")
    rights = records[0]["draft"]["release"]["rights"]
    binding.update(
        primary_approvals=[rights["approval"]],
        release_grants={rights["approval"]: digest(encoded(rights))},
    )
    scoped.commit(binding, *records)
    return scoped, entry, lambda: [scoped.commit(record) for record in evidence]


def test_scoped_hold_queues_only_in_its_own_ledger(isolated, review, monkeypatch):
    from pjt03.operations import release_edit, shared_run

    base, _ = isolated
    scoped, entry, copy_evidence = hold_in_a_run(isolated, monkeypatch)
    due = entry["draft"]["due"]
    marker = base.get(*CURRENT)
    before = review[1][:]
    req = pbody(article(isolated))
    err(isolated, PROPOSALS, req, 409, "PERMISSION_CHANGED")
    assert not list(scoped.query("CACHE", "CORRECTION_RECEIPT#"))
    copy_evidence()
    resp = call(isolated, PROPOSALS, req)
    assert resp["phase"] == "PROPOSING" and resp == call(isolated, PROPOSALS, req)
    assert article(isolated)["correction"]["phase"] == "PROPOSING"
    assert base.get(*CURRENT) == marker and review[1] == before
    assert not list(base.query("CACHE", "CORRECTION_RECEIPT#"))
    from pjt03.daily.desk import Desk
    from pjt03.operations import shared_io

    scoped, frozen, permit = shared_run.session(current(isolated))
    mock_send(monkeypatch, review, review[0]["title"])
    with shared_io.isolated(scoped, frozen, inputs(current(isolated))):
        worker = Desk(scoped, frozen, permit)
        release_edit.recheck(worker, datetime.fromisoformat(due).date())
    result = article(isolated)
    assert result["correction"]["proposal_set"]["state"] == "READY_TO_REVIEW", result["correction"]
    assert base.get(*CURRENT) == marker and review[1] == before + ["article"]
    assert "proposal_set" not in base.get("CACHE", entry["sk"])["draft"]
    (proposal,) = scoped.query("PROBE#" + due, "TRY#")
    assert proposal["stage"] == "article" and proposal["route"]["model"] == "gpt-6-luna"


def test_concurrent_replay_after_receipt_miss(isolated, review, monkeypatch):
    store, _ = isolated
    req = pbody(review[0])
    original = type(store).get
    committed = []

    def overlap(self, pk, sk):
        row = original(self, pk, sk)
        if pk == "CACHE" and sk.startswith("CORRECTION_RECEIPT#") and not committed:
            committed.append(None)
            committed[0] = call(isolated, PROPOSALS, req)
        return row

    monkeypatch.setattr(type(store), "get", overlap)
    assert call(isolated, PROPOSALS, req) == committed[0]
    assert article(isolated)["correction"]["proposal_count"] == 1
    assert len(list(store.query("CACHE", "CORRECTION_RECEIPT#"))) == 1


def test_closed_proposal_even_if_full(isolated, review, monkeypatch):
    from pjt03.daily.desk import Desk
    from pjt03.operations import release_edit
    from pjt03.operations.runtime import active

    _, _, busy = propose(isolated, review, monkeypatch, wait=False)
    store, clock = isolated
    before = review[1][:]
    clock.at = datetime.fromisoformat(busy["correction"]["edit_until"])
    monkeypatch.setattr(release_edit, "occupied", lambda *_: 99)
    assert article(isolated)["correction"]["blocked_reason"] == "WINDOW_CLOSED"
    release_edit.recheck(Desk(store, clock, active(store, clock.at)), clock.at.date())
    result = article(isolated)["correction"]
    assert result["phase"] == "IDLE" and result["proposal_set"]["error_code"] == "WINDOW_CLOSED"
    assert review[1] == before


def test_unknown_provider_result_is_not_retried(isolated, review, monkeypatch):
    _, _, busy = propose(isolated, review, monkeypatch, wait=False)
    attempts = []

    def uncertain(*args, **kwargs):
        attempts.append(1)
        raise TimeoutError

    monkeypatch.setattr(models, "send_once", uncertain)
    failed = step(isolated)
    assert failed["title"] == busy["title"]
    assert failed["correction"]["proposal_set"]["error_code"] == "UNAVAILABLE"
    step(isolated)
    call(isolated, PROPOSALS, pbody(failed))
    assert step(isolated)["correction"]["proposal_set"]["error_code"] == "UNAVAILABLE"
    assert len(attempts) == 1


def test_failed_direct_check_without_findings_allows_only_direct_edit(
    isolated, review, monkeypatch
):
    item = review[0]
    edit(isolated, item, title=item["title"].removesuffix("の検証"))
    monkeypatch.setattr(
        models, "send_once", lambda *args, **kwargs: models.WireReply(200, dict(text="{}"))
    )
    held = step(isolated)
    assert held["state"] == "HELD" and not held["findings"] and held["editable"]
    assert "correction" not in held
    err(isolated, PROPOSALS, pbody(held), 409, "INVALID_STATE")
    edit(isolated, held, title=item["title"])
    assert article(isolated)["state"] == "RECHECK"


@pytest.mark.parametrize("six", [False, True])
def test_discussion_is_manual_only(isolated, monkeypatch, request, six):
    from test_six_articles import held_release

    from pjt03.daily.approval import bind_draft
    from pjt03.operations.release_edit import PREFIX

    store, clock = isolated
    if six:
        calls = held_release(isolated, monkeypatch)
    else:
        review = request.getfixturevalue("review")
        calls = review[1]
        mock_send(monkeypatch, review, review[0]["title"])
    (entry,) = store.query("CACHE", PREFIX)
    row = entry["draft"]

    def persist():
        bind_draft(row, entry["revision"])
        store.commit(entry)

    original = row["findings"]
    row["findings"] = [dict(original[0], field="discussion", position=1)]
    persist()
    before = calls[:]
    err(isolated, PROPOSALS, pbody(article(isolated)), 409, "INVALID_STATE")
    assert calls == before
    row["findings"].extend(original)
    persist()
    call(isolated, PROPOSALS, pbody(article(isolated)))
    review_item = step(isolated)
    assert all(
        p["field"] != "discussion" for p in review_item["correction"]["proposal_set"]["items"]
    )
    (entry,) = store.query("CACHE", PREFIX)
    row = entry["draft"]
    row["proposal_set"]["items"][0].update(
        field="discussion", before=row["item"]["discussion"], after="何を比べますか？"
    )
    persist()
    old = article(isolated)
    pset = old["correction"]["proposal_set"]
    before = calls[:]
    err(isolated, REVISIONS, rbody(old, pset), 409, "PROPOSAL_SET_INVALID")
    assert call(isolated, REVISIONS, rbody(old, pset, "skip"))["outcome"] == "unchanged"
    assert step(isolated)["version"] == old["version"] and calls == before
    edit(isolated, old, discussion="どの条件を確かめたいですか？")
    assert article(isolated)["state"] == "RECHECK" and calls == before
