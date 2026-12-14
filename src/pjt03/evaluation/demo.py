"""Generated exercise records, unrelated to any real article, trial key, or result."""

from datetime import timedelta

from pjt03.common.clock import CANDIDATE_START, OBSERVE_START, millis
from pjt03.evaluation import OBSERVATION, OPERATION
from pjt03.evaluation.metrics import ALLOCATION, TOPICS
from pjt03.evaluation.sampling import comparison, sample_order, split


def item(n, observation=False):
    start = OBSERVE_START if observation else CANDIDATE_START
    at = millis(start + timedelta(days=n // 3))
    uid = f"demo-{'obs' if observation else 'test'}-{n}"
    row = dict(
        primary=True,
        source="fiction",
        language="ja",
        event=uid,
        canonical_url=f"https://example.invalid/{uid}",
        version_id=f"{uid}-v1",
        published_at=at,
        fetched_at=at + 1000,
    )
    if observation:
        return dict(**row, seen=False, title="架空のニュース", categories=["cs.CL"])
    return dict(**row, model_used=False, usable=True)


def observation():
    return dict(
        closed=True,
        complete_days=list(OBSERVATION),
        development=[],
        observe=[item(i, True) for i in range(42)],
    )


def selection():
    return dict(
        compare=comparison(observation()),
        development=[],
        sources=["fiction"],
        extended=False,
        candidates=[item(i) for i in range(60)],
    )


def labeled(order):
    labels = {}
    for row in order["rows"]:
        n = int(row["event"].split("-")[-1])
        labels[row["id"]] = {
            "class": "related" if n < 45 else "ai" if n < 53 else "other",
            "lectures": [4] if n < 45 else [],
            "topic": "K04" if n < 45 else None,
            "reason": "架空の区分",
            "facts": "架空の事実",
        }
    return dict(order=order, labels=labels)


def records():
    selection_data = selection()
    compare = selection_data["compare"]
    fixed = split(labeled(sample_order(selection_data)))
    results = {
        r["id"]: dict(
            version_id=r["version_id"],
            primary=4,
            draft_correct=i % 5 != 0,
            held=i % 5 == 0,
            reversed=False,
            same_error=True,
            approved_correct=None,
            question="revise",
        )
        for i, r in enumerate(fixed["final"])
    }
    topics = ["practice", *TOPICS.values(), *(k for k in TOPICS.values() for _ in range(3))]
    questions = [dict(event=f"fiction-{i}", topic=k, key=[0, 1]) for i, k in enumerate(topics)]
    participants = {
        number: dict(delayed={k: [[0, 1], [1, 2], []] for k in TOPICS}, lookup_s=65, reuse=False)
        for number in ALLOCATION
    }
    measurements = {
        g["day"]: dict(
            selected=3,
            selection_s=100,
            active_s=720 if g["mode"] == "tool" else 1200,
            wait_s=0,
            same_policy=True,
        )
        for g in compare["groups"]
    }
    days = {
        d: dict(
            completed_at=d + "T07:01:00+09:00",
            published=int(i >= 2),
            candidates=int(i >= 1),
            notified=i >= 2,
            duplicate=False,
            failures=[],
        )
        for i, d in enumerate(OPERATION)
    }
    days[OPERATION[-1]]["failures"] = ["external"]
    charges = [
        dict(id=f"fiction-{i}", delivery_day=d, reserved_micro_usd=100000, actual_micro_usd=70000)
        for i, d in enumerate(OPERATION)
    ]
    artificial = [
        dict(
            id=str(i),
            has_error=i < 10,
            held=i < 8,
            type=("number", "unit", "actor", "comparison", "cause")[i % 5],
        )
        for i in range(20)
    ]
    return dict(
        mode="synthetic",
        trial=dict(questions=questions, participants=participants),
        accuracy=dict(
            split=fixed,
            results=results,
            settings_version="demo",
            settings_fixed_at=10,
            first_run_at=11,
        ),
        artificial=artificial,
        operations=dict(days=days, charges=charges, web_only=False, ledger_complete=True),
        work=dict(compare=compare, measurements=measurements),
    )
