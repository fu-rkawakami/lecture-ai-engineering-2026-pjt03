"""Five-field articles and quizzes saved before the six-field format, through the deployed API."""

import json

import pytest
from test_daily_cycle import MORNING
from test_operations import call, mock_services, start, wake
from test_operations import env as env

from pjt03.daily import policy
from pjt03.editorial.selection import ROOT
from pjt03.reader.contract import ApiError, validate

SAVED = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_text())[0]["responses"]
QUIZ, ARTICLE = SAVED["question"], SAVED["article"]
# Everything that explains or grades the quiz. Keys are checked separately from their text.
TEXT = (QUIZ["rationale"], *QUIZ["conditions"], *(ARTICLE[k] for k in ("explanation", "focus")))
KEYS = {"answer", "solution", "rationale", "conditions", "commentary", "grade", "topic"} | {
    f"{k}correct" for k in ("", "choice_", "reason_")
}


def keys(value):
    if isinstance(value, dict):
        return set(value).union(*map(keys, value.values()))
    return set().union(*map(keys, value)) if isinstance(value, list) else set()


def hidden(response):
    text = json.dumps(response, ensure_ascii=False)
    assert all(part not in text for part in (*TEXT, ARTICLE["discussion"]))
    assert KEYS.isdisjoint(keys(response))


@pytest.fixture
def legacy(env, monkeypatch):
    """Draft in the old format, then approve, publish and read with the current default."""
    current = policy.NEW_ARTICLE_FORMAT
    assert current == "six"
    calls = mock_services(env, monkeypatch)
    start(env)
    assert wake(env) == "DONE"
    monkeypatch.setattr(policy, "NEW_ARTICLE_FORMAT", current)
    (draft,) = call(env, "admin/desk")["articles"]
    # The owner can still inspect the saved quiz and its key before approving it.
    assert "article_format" not in draft
    assert {k: draft["question"][k] for k in QUIZ} == QUIZ
    call(
        env,
        "admin/decision",
        dict(
            id=draft["id"],
            version=draft["version"],
            action="approve_both",
            confirmed=True,
            confirmed_article_format="legacy",
            reason="照合済み",
        ),
    )
    env[1].at = MORNING
    assert wake(env) == "PUBLISHED"
    sent = calls[:]
    yield draft["id"]
    assert calls == sent  # Reading and grading never call a model.


def submission(detail, choice, reason):
    shown = detail["question"]["challenge"]
    return dict(
        entry_id=detail["article"]["entry_id"],
        entry_version=detail["article"]["entry_version"],
        question_version=detail["question"]["question_version"],
        operation_id=detail["operation"]["operation_id"],
        choice=shown["choices"].index(QUIZ["choices"][choice]),
        reason=shown["reasons"].index(QUIZ["reasons"][reason]),
    )


def test_nothing_before_submission_reveals_the_key(env, legacy):
    path = "v1/news/" + legacy
    detail = call(env, path, user="reader")
    assert detail["kind"] == "exercise" and "article_format" not in detail
    monitor = call(env, "probe/news/" + legacy, user="probe")
    assert monitor["kind"] == "read_only" and "operation" not in monitor
    for response in (detail, monitor):
        validate("NewsDetail", response)
        assert set(response["question"]) == {"question_id", "question_version", "challenge"}
        shown = response["question"]["challenge"]
        assert set(shown) == {"situation", "choices", "reasons"}
        assert shown["situation"] == QUIZ["situation"]
        for field in ("choices", "reasons"):
            assert sorted(shown[field]) == sorted(QUIZ[field])
    listing = call(env, "v1/news", user="reader")
    assert listing["total"] == 1
    for response in (listing, detail, monitor):
        hidden(response)
    # A refused submission must not reveal the key either, nor spend the receipt.
    url = "v1/practice/" + detail["question"]["question_id"] + "/answers"
    body = submission(detail, *QUIZ["answer"])
    for bad in (dict(body, choice=3), dict(body, question_version="0" * 64)):
        with pytest.raises(ApiError) as refused:
            call(env, url, bad, user="reader")
        assert refused.value.code == str(refused.value)
        assert refused.value.code in ("INVALID_INPUT", "STALE_QUESTION")
    assert not call(env, url, body, user="reader")["already_counted"]


@pytest.mark.parametrize("choice, reason", [(0, 1), (0, 0), (2, 1), (1, 2)])
def test_saved_key_is_read_after_submission(env, legacy, choice, reason):
    path = "v1/news/" + legacy
    detail = call(env, path, user="reader")
    url = "v1/practice/" + detail["question"]["question_id"] + "/answers"
    body = submission(detail, choice, reason)
    result = call(env, url, body, user="reader")
    validate("Feedback", result)
    right = (choice == QUIZ["answer"][0], reason == QUIZ["answer"][1])
    assert (result["choice_correct"], result["reason_correct"]) == right
    assert result["correct"] == all(right)
    shown, solution = detail["question"]["challenge"], result["solution"]
    assert shown["choices"][solution["choice"]] == QUIZ["choices"][QUIZ["answer"][0]]
    assert shown["reasons"][solution["reason"]] == QUIZ["reasons"][QUIZ["answer"][1]]
    assert solution["rationale"] == QUIZ["rationale"]
    assert solution["conditions"] == [
        QUIZ["conditions"][QUIZ["choices"].index(label)] for label in shown["choices"]
    ]
    assert all(
        result["commentary"][k] == ARTICLE[k] for k in ("explanation", "focus", "discussion")
    )
    assert call(env, url, body, user="reader") == dict(result, already_counted=True)
    # Opening the article again starts over. An earlier answer never unlocks the key.
    hidden(call(env, path, user="reader"))
