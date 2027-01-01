"""The generated client and the local reader must share one closed contract."""

import pytest
from jsonschema import Draft202012Validator
from test_early_operations import isolated as isolated
from test_operations import call
from test_operations import env as env

from pjt03.operations import shared_run
from pjt03.reader.contract import ApiError, specification, validate, validate_query


def test_paths_scopes_and_response_schemas():
    doc = specification()
    assert doc["openapi"].startswith("3.1.")
    assert doc["servers"] == [{"url": "/api/v1"}]
    operations = {
        (path, method): op
        for path, methods in doc["paths"].items()
        for method, op in methods.items()
    }
    access = {
        ("/session", "get"): {"Reader", "Trial"},
        ("/news", "get"): {"Reader", "Review", "Monitor"},
        ("/news/{entry_id}", "get"): {"Reader", "Review", "Monitor"},
        ("/news/{entry_id}/interest", "get"): {"Reader"},
        ("/news/{entry_id}/interest", "post"): {"Reader"},
        ("/practice/{question_id}/answers", "post"): {"Reader", "Review"},
        ("/review", "get"): {"Review"},
        ("/events", "post"): {"Reader"},
        ("/trial", "get"): {"Trial"},
        ("/trial/withdraw", "post"): {"Trial"},
        ("/trial/responses", "post"): {"Trial"},
    }
    assert operations.keys() == access.keys()
    assert len({op["operationId"] for op in operations.values()}) == len(access)
    for path, op in operations.items():
        assert all(len(auth) == 1 for auth in op["security"])
        assert {next(iter(auth)) for auth in op["security"]} == access[path]
        assert {"401", "403"} <= op["responses"].keys()
    for path, expected in [
        (("/news", "get"), "NewsPage"),
        (("/news/{entry_id}", "get"), "NewsDetail"),
        (("/practice/{question_id}/answers", "post"), "Feedback"),
    ]:
        op = operations[path]
        response = op["responses"]["200"]["content"]["application/json"]["schema"]
        assert response == {"$ref": "#/components/schemas/" + expected}
    body = operations["/practice/{question_id}/answers", "post"]["requestBody"]
    assert (
        body["content"]["application/json"]["schema"]["$ref"] == "#/components/schemas/Submission"
    )


def test_closed_objects_and_local_references():
    doc = specification()
    for schema in doc["components"]["schemas"].values():
        Draft202012Validator.check_schema(schema)

    def visit(value):
        if isinstance(value, dict):
            if value.get("type") == "object":
                assert value.get("additionalProperties") is False
                assert set(value["required"]) <= value["properties"].keys()
            if "$ref" in value:
                path = value["$ref"]
                assert path.startswith("#/components/")
                target = doc
                for part in path[2:].split("/"):
                    target = target[part]
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(doc)


def test_delayed_trial_never_carries_a_solution_or_future_material():
    challenge = {"situation": "テスト", "choices": ["A", "B", "C"], "reasons": ["D", "E", "F"]}
    ids = {"presentation_id": "sample", "operation_id": "op"}
    step = ids | {"kind": "delayed", "summary": "架空", "challenge": challenge}
    validate("TrialStep", step)
    solution = {"choice": 0, "reason": 2, "rationale": "架空", "conditions": ["G", "H", "I"]}
    for extra in [
        {"solution": solution},
        {"explanation": "先取り"},
        {"participant": "01"},
        {"challenge": challenge | {"solution": solution}},
        {"next": step},
    ]:
        with pytest.raises(ApiError, match="INVALID_RESPONSE"):
            validate("TrialStep", step | extra)
    validate("TrialStep", step | {"kind": "example", "solution": solution, "explanation": "例"})
    validate("TrialStep", {"kind": "waiting"})
    validate("TrialResponse", ids | {"kind": "skip"}, request=True)
    with pytest.raises(ApiError, match="INVALID_INPUT"):
        validate("TrialResponse", ids | {"kind": "skip", "choice": 0}, request=True)


def test_recommendations_only_identify_public_targets_when_ready():
    plan = {"status": "WAITING", "topic": "K04", "due_at": "2027-02-15T10:00:00+09:00"}
    target = {"entry_id": "test", "reason": "別の架空事例"}
    validate("ReviewPage", {"plans": [plan, plan | target | {"status": "READY"}]})
    for bad in (plan | target, plan | {"status": "READY"}, plan | {"profile_id": "other"}):
        with pytest.raises(ApiError, match="INVALID_RESPONSE"):
            validate("ReviewPage", {"plans": [bad]})


def test_session_before_and_after_manual_run_identity(isolated):
    validate("Session", call(isolated, "v1/session"))
    shared_run.start(*isolated, "owner")
    live = call(isolated, "v1/session")
    validate("Session", live)  # servers that do not return run_id yet
    for role in ("operator", "reader", "trial"):
        validate("Session", {"role": role})

    run = live | {"run_id": "a" * 32, "paused": False}
    validate("Session", run)
    validate("Session", run | {"paused": True})
    validate("Session", {"role": "operator", "run_id": None})
    for bad in [
        {"role": "operator", "run_id": None, "paused": False},
        {"role": "reader", "run_id": None},
        {"role": "operator", "paused": True},
        {"role": "operator", "run_id": "a" * 32},
        run | {"run_id": "A" * 32},
        run | {"run_id": ""},
        run | {"paused": None},
        run | {"role": "reader"},
        run | {"shared_daily": False},
        run | {"session_until": "2027-01-11T00:00:00+09:00"},
        *({k: v for k, v in run.items() if k != name} for name in ("paused", "manual_day")),
    ]:
        with pytest.raises(ApiError, match="INVALID_RESPONSE"):
            validate("Session", bad)


def test_manual_run_header_never_becomes_a_query():
    doc = specification()
    used = {
        (path, method)
        for path, methods in doc["paths"].items()
        for method, op in methods.items()
        for p in op.get("parameters", ())
        if p["in"] == "header" and p["name"] == "X-Manual-Run" and not p.get("required")
    }
    assert used == {
        ("/news", "get"),
        ("/news/{entry_id}", "get"),
        ("/news/{entry_id}/interest", "get"),
        ("/news/{entry_id}/interest", "post"),
        ("/practice/{question_id}/answers", "post"),
    }
    for path, method in used:
        assert doc["paths"][path][method]["responses"]["409"] == {
            "$ref": "#/components/responses/Conflict"
        }
    validate_query("/news", {"q": "架空"})
    with pytest.raises(ApiError, match="INVALID_INPUT"):
        validate_query("/news", {"X-Manual-Run": "a" * 32})
