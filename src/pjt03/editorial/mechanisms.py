"""Explicit comparison only. The selection catalog and archived proofs are immutable."""

import json
from functools import cache

from pjt03.common.config import Hold, digest, encoded, fixture_url
from pjt03.editorial.selection import ROOT, TOPICS, exact


def validate(rows):
    if not isinstance(rows, list):
        raise Hold("INVALID_MECHANISM")
    result = {}
    for row in rows:
        exact(row, "topic lecture source concept mechanism holds_when must_not_claim")
        k, n = row["topic"], row["lecture"]
        if (
            type(k) is not str
            or type(n) is not int
            or n == 13
            or n not in TOPICS.get(k, {}).get("lectures", ())
            or row["source"] != "config/topics.json#" + k
            or (k, n) in result
            or not all(
                type(row[f]) is str and row[f].strip()
                for f in ("concept", "mechanism", "holds_when", "must_not_claim")
            )
        ):
            raise Hold("INVALID_MECHANISM")
        result[k, n] = dict(row)
    return result


@cache
def _catalog():
    return validate(json.loads((ROOT / "config/mechanisms.json").read_text(encoding="utf-8")))


def lookup(selection):
    """No inference from a secondary lecture or a missing topic."""
    entry = _catalog().get((selection.topic, selection.primary))
    if entry is None:
        return None
    return dict(entry, version=digest(encoded(entry)))


def bind(reference, entry):
    # Trial verdicts must not survive a change of the checking instructions.
    rule = digest(guide("check").encode())
    return digest(encoded(["lecture-mechanism-v2", reference, entry["version"], rule]))


def for_event(event, selection, fields):
    if (
        "lecture_mechanism" in fields
        or selection.event != event
        or not selection.included
        or not all(fixture_url(story.url) for story in event.stories)
    ):
        raise Hold("PURPOSE_DENIED")
    if "selection" in fields:
        chosen = fields["selection"]
        if (
            not isinstance(chosen, dict)
            or chosen.get("primary") != selection.primary
            or chosen.get("topic") != selection.topic
        ):
            raise Hold("TOPIC_REVIEW")
    return lookup(selection)


# Replace only the teaching clauses of the pinned baseline. Fail on template drift.
_BASELINES = (
    "explanation：講義の考え方をこの結果に当てはめる一文。\nfocus：別の事例でも確認すべき点を短く。\ndiscussion：判断が分かれそうな問いを一つ。",
    "explanation は講義の知識で今回の変更をどう読み解けるか、focus は導入や比較の判断で何を確かめるか。両方合わせて150字を目安にする。discussion は他の人と話し合う具体的な問いを一つ。",
    "explanation は講義に結び付く判断を一つ、focus は判断に必要な確認事項を一つ、discussion はそれをどう確かめるかを問う具体的な疑問文。",
    "explanation ではその事実から講義で学んだ判断のどこが問題になるかを一文で示す。focus は判断のためにまだ確認すべき点を一つ挙げる。discussion はその確認方法を問う。",
)


def guide(name):
    return (ROOT / "prompts" / f"mechanism-{name}.txt").read_text(encoding="utf-8").strip()


def apply(prompt, stage, entry, fields):
    fields["lecture_mechanism"] = entry
    if stage == "check":
        if (
            not isinstance(fields.get("reference"), str)
            or not fields.get("criteria")
            or fields["criteria"][0] != TOPICS[entry["topic"]]
        ):
            raise Hold("REVISION_MISMATCH")
        fields["reference"] = bind(fields["reference"], entry)
        return prompt + "\n" + guide("check")
    if sum(prompt.count(s) for s in _BASELINES) != 1:
        raise Hold("UNSUPPORTED_TEMPLATE")
    original = next(s for s in _BASELINES if s in prompt)
    prompt = prompt.replace(original, guide("article"))

    if "repair_request" in fields or "revision_request" in fields:
        prompt += "\n" + guide("revision")
    return prompt
