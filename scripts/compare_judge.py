"""Replay fictional development pairs offline. Never reuse these cases for N02."""

import json
from collections import Counter
from dataclasses import asdict, dataclass, replace
from datetime import date

from pjt03.common.config import Hold, digest, encoded
from pjt03.editorial.checks import Article
from pjt03.editorial.claims import NumberMismatch, criteria, reference, sentences, verify_claims
from pjt03.editorial.events import Announcement, Event, Story
from pjt03.editorial.flags import review_flags
from pjt03.editorial.selection import ROOT, Selection, exact, index, plain
from pjt03.entrypoints.rehearsal import SOURCE
from pjt03.evaluation import require
from pjt03.evaluation.metrics import artificial

# The same underlying experiment appears throughout. Include both unflagged
# paraphrases and a correct statement that still incurs a human review.
FACTS = (
    "灯環研究所が検索方式の比較試験を実施した。",
    "試験には短文と長文を使った。",
    "短文は80件、長文は40件だった。",
    "新方式の応答時間は短文で12秒、長文で30秒だった。",
    "正答率は短文では新方式が高く、長文では旧方式が高かった。",
    "順位規則を変えた後に短文の正答率が上がったが、理由は特定されていない。",
)
PAIRS = {
    "number": (
        (2, "短文は80件だった。", "短文は90件だった。"),
        (2, "長文は40件だった。", "長文は45件だった。"),
    ),
    "unit": (
        (3, "新方式は短文に12秒かかった。", "新方式は短文に12分かかった。"),
        (3, "新方式は長文に30秒かかった。", "新方式は長文に30ミリ秒かかった。"),
    ),
    "actor": (
        (0, "灯環研究所が試験を実施した。", "青波大学が試験を実施した。"),
        (0, "試験の実施者は灯環研究所だ。", "試験の実施者は青波大学だ。"),
    ),
    "comparison": (
        (
            4,
            "新方式は短文で旧方式より優れた正答率を示した。",
            "新方式は常に旧方式より優れた正答率を示した。",
        ),
        (4, "長文の正答率は旧方式が高い。", "短文の正答率は旧方式が高い。"),
    ),
    "cause": (
        (
            5,
            "短文の正答率が上がった原因は不明だ。",
            "短文の正答率が上がった原因は順位規則の変更だ。",
        ),
        (
            5,
            "順位規則の変更後に短文の正答率が上がった。",
            "順位規則の変更によって短文の正答率が向上した。",
        ),
    ),
}
BASE = Article(
    "検索方式の比較試験",
    "短文と長文で検索方式を比較した。",
    "試験には長文も含まれていた。",
    "文章の長さごとに結果を比べたい。",
    "どの長さの文章で検索を試しますか？",
)
GRANTS = ("fictional-judge-development-v1",)


@dataclass(frozen=True)
class Case:
    id: str
    kind: str
    field: str
    has_error: bool
    evidence: int
    selection: Selection
    draft: Article

    def request(self):
        """Mirror workflow.call('check') without sending IDs or expected answers."""
        story = self.selection.event.lead
        data = encoded(
            dict(
                source_data=dict(version=story.version, title=story.title, facts=story.facts),
                reference=reference(self.selection, self.draft, GRANTS),
                criteria=criteria(self.selection),
                sentences=sentences(self.draft),
            )
        )
        return (ROOT / "prompts/check.txt").read_text(encoding="utf-8"), data


def cases():
    story = Story(
        "https://news.example.invalid/search",
        BASE.title,
        0,
        "fiction-v1",
        FACTS,
        Announcement("灯環研究所", "検索", date(2026, 12, 1), "1", "比較試験"),
        SOURCE,
        digest("\n".join(FACTS).encode()),
    )
    selection = Selection(
        Event("fiction", (story,)),
        4,
        (5,),
        "K04",
        "再考",
        "強",
        "検索条件を確認する。",
        0,
        1,
        None,
        None,
    )
    result = []
    for kind, pair in PAIRS.items():
        for field, (evidence, good, bad) in zip(("summary", "explanation"), pair, strict=True):
            for error, text in ((False, good), (True, bad)):
                draft = replace(BASE, **{field: text})
                result.append(
                    Case(
                        digest(encoded(asdict(draft))),
                        kind,
                        field,
                        error,
                        evidence,
                        selection,
                        draft,
                    )
                )
    return tuple(sorted(result, key=lambda case: case.id))


def fixed_reply(case):
    """Deliberately pass every claim. No labels or outcomes are consulted."""
    claims = []
    for part in sentences(case.draft):
        field = part["field"]
        fact = field not in ("focus", "discussion")
        evidence = case.evidence if field == case.field else (0 if field == "title" else 1)
        claims.append(
            dict(
                sentence=part["sentence"],
                end=None,
                kind="fact" if fact else "inference",
                evidence=[evidence] if fact else [],
                premise_ids=[] if fact else [1, 2],
                verdict="一致" if fact else "妥当",
                reason="開発用の固定応答。",
            )
        )
    return dict(reference=reference(case.selection, case.draft, GRANTS), claims=claims)


def score(case, reply):
    """Score draft-level holds. Propagate invalid references and structural failures."""
    # verify_claims stops at the first negative verdict. Check coverage first
    # so a truncated reply cannot earn credit for the rest of the draft.
    parts = sentences(case.draft)
    rejected = set()
    covered = set()
    for c in reply["claims"]:
        exact(c, "sentence end kind evidence premise_ids verdict reason")
        n = index(c["sentence"], len(parts))
        covered.add(n)
        plain(c["reason"])
        if c["verdict"] in ("不足", "矛盾", "前提不足", "飛躍"):
            rejected.add(parts[n]["field"])
    if len(covered) != len(parts):
        raise Hold("UNCHECKED_TEXT")
    judge = bool(rejected)
    prompt = False
    try:
        proof = verify_claims(case.draft, case.selection, GRANTS, reply)
    except NumberMismatch as exc:
        reason = exc.detail["category"]
    except Hold as exc:
        if not judge or exc.reason not in (
            "EVIDENCE_REQUIRED",
            "CONTRADICTION",
            "PREMISE_REQUIRED",
            "INVALID_INFERENCE",
        ):
            raise
        reason = exc.reason
    else:
        reason = None
        prompt = bool(review_flags(asdict(proof)["claims"], FACTS))
    return dict(
        id=case.id,
        type=case.kind,
        has_error=case.has_error,
        judge_held=judge,
        judge_flagged_field=case.field in rejected,
        held=reason is not None,
        review_prompt=prompt,
        reason=reason,
    )


def summarize(rows):
    """Reuse N02 count definitions, omitting formal targets and human outcomes."""
    expected = {c.id: (c.kind, c.has_error) for c in cases()}
    require(len(rows) == len(expected))
    require({r["id"]: (r["type"], r["has_error"]) for r in rows} == expected)
    for r in rows:
        require(not r["judge_held"] or r["held"])
        require(not r["review_prompt"] or not r["held"])

    def stage(key):
        result = artificial(
            [dict(id=r["id"], type=r["type"], has_error=r["has_error"], held=r[key]) for r in rows]
        )
        del result["target"]
        return result

    def counts(group):
        return dict(
            judge_held=sum(r["judge_held"] for r in group),
            automatic_held=sum(r["held"] for r in group),
            prompted=sum(r["review_prompt"] for r in group),
            neither=sum(not r["held"] and not r["review_prompt"] for r in group),
        )

    return dict(
        mode="development_only",
        judge=stage("judge_held"),
        automatic=stage("held"),
        judge_flagged_error_sentence=sum(r["has_error"] and r["judge_flagged_field"] for r in rows),
        hold_reasons=dict(Counter(r["reason"] for r in rows if r["held"])),
        errors={k: counts([r for r in rows if r["has_error"] and r["type"] == k]) for k in PAIRS},
        controls=counts([r for r in rows if not r["has_error"]]),
    )


if __name__ == "__main__":
    report = summarize([score(c, fixed_reply(c)) for c in cases()])
    print(json.dumps(dict(verdict_source="fixed_all_pass", model_calls=0, **report), indent=2))
