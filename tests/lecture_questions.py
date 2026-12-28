"""Offline paired question experiment for #42. No network, publishing or answer storage."""

import json
import re
from dataclasses import asdict, dataclass, replace
from decimal import Decimal
from pathlib import Path
from random import Random

from lecture_cases import Case
from lecture_round_two import ROUND_TWO

from pjt03.adapters.models import _http_request
from pjt03.common.config import Hold, digest, encoded
from pjt03.editorial import checks, claims, paper_pilot
from pjt03.editorial.bulletin_policy import check_detail
from pjt03.editorial.response import parse_response
from pjt03.editorial.selection import ROOT, exact
from pjt03.run_control.costs import SOL

PROMPTS = Path(__file__).with_name("lecture_prompts")
# Frozen for this comparison only. Include reasoning and visible output in both arms.
QUESTION_LIMITS = (paper_pilot.DAILY_LIMITS["question"][0], 4608)
# Only the literal between a pair's two settings may change. No preferred answer or reason.
SETTINGS = {
    "paper-a": ("重み本体の保存量の上限は48MB", "重み本体の保存量の上限は24MB"),
    "bulletin-a": ("必要な記録の最低取得件数は4件", "必要な記録の最低取得件数は7件"),
    "release-a": ("防ぎたい誤りは型の不一致", "防ぎたい誤りは台帳との不一致"),
    "record-a": ("1件当たりの出力は100トークン", "1件当たりの出力は800トークン"),
}


def trials():
    """Keep every (case, run) slot. Both arms share its draft or hold."""
    for run in (1, 2):
        for case in ROUND_TWO:
            if case.name in SETTINGS:
                yield case, run


def _text(name):
    return (PROMPTS / name).read_text(encoding="utf-8").strip()


# A unit can apply to a list or a range. Parse whole quantities before comparing.
_TOKENS = re.compile(
    r"(?P<number>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
    r"|(?P<unit>mb(?![a-z])|件|トークン)"
    r"|(?P<join>から|または|もしくは|か|と|[-–—~〜、・,/])|\S"
)
_UNITS = {"paper-a": "mb", "bulletin-a": "件", "record-a": "トークン"}


def _quantity_hit(text, unit, values):
    pending = False
    for token in _TOKENS.finditer(text):
        if token.lastgroup == "number":
            pending |= Decimal(token.group().replace(",", "")) in values
        elif token.lastgroup != "join":
            if pending and token.group() == unit:
                return True
            pending = False
    return False


def _specification(name, field, sentence):
    """Only clearly identified specifications can repeat a setting without a hold."""
    if re.search(
        r"固定|必要とする|必須|以内|以上|以下|超え|超過|まで|未満|満たな|防[ぐぎが]|優先|上限|最低|制約|に限る",
        sentence,
    ):
        return False
    if name == "release-a":
        return bool(re.search(r"検出|検知|検査|照合|識別|見つけ|拾[えう]", sentence))
    if field != "situation" or name == "record-a":
        return False
    return bool(re.search(r"案|方式|候補|仕様|実測", sentence))


def _setting_checks(case, q, *, second):
    """Record shared specifications without treating every match as a constraint."""
    old, new = SETTINGS[case.name]
    labels = {checks.fold(x.split("は")[-1]) for x in (old, new)}
    unit = _UNITS.get(case.name)
    values = {Decimal(x.removesuffix(unit)) for x in labels} if unit else set()

    def matches(sentence):
        if unit:
            return _quantity_hit(sentence, unit, values)
        return any(value in _compact(sentence) for value in labels)

    fields = []
    if not second:
        fields.append(("situation", (q.situation.replace(old, "", 1),)))
        fields.append(("choices", q.choices))
    fields.append(("reasons", q.reasons))
    hits = []
    hold = False
    for field, texts in fields:
        for pos, text in enumerate(texts):
            sentences = [s for s in checks.fold(text).split("。") if matches(s)]
            if sentences:
                hits.append((field, pos, "setting"))
                if not all(_specification(case.name, field, s) for s in sentences):
                    hold = True
    return tuple(hits), hold


def _change(case, a):
    old, new = SETTINGS[case.name]
    if a.topic != case.topic:
        raise Hold("TOPIC_MISMATCH")
    if a.situation.count(old) != 1 or old not in a.situation.split("。")[:-1]:
        raise Hold("PAIR_CONSTRAINT")
    targets = [i for i, condition in enumerate(a.conditions) if new in condition]
    if len(targets) != 1 or targets[0] == a.answer[0]:
        raise Hold("PAIR_CONDITION")
    target = targets[0]
    # An exact affirmative condition avoids guessing the scope of a negation.
    if a.conditions[target].removesuffix("。") not in (new, new + "の場合"):
        raise Hold("PAIR_CONDITION")
    return a.situation.replace(old, new, 1), target


@dataclass(frozen=True)
class Outcome:
    binding: str
    question: checks.Question | None
    normal_hold: str = ""
    pair_hold: str = ""
    hits: tuple = ()


def comparison_plan(drafts, *, banned):
    """Keep missing drafts as holds in both arms. No automatic replacement."""
    slots = list(trials())
    if set(drafts) - {(c.name, r) for c, r in slots}:
        raise Hold("UNKNOWN_TRIAL")
    for i, (case, run) in enumerate(slots):
        draft = drafts.get((case.name, run))
        arms = ("baseline", "candidate")
        if (i + run) % 2 == 0:
            arms = arms[::-1]
        for arm in arms:
            try:
                row = Trial(case, draft, arm, run)
                values = asdict(draft)
                if case.name.startswith("bulletin-"):
                    check_detail(values)
                checks.article(values, case.selection(), banned)
                row.request()
            except Hold as exc:
                row = exc.reason
            yield (case.name, run, arm), row


def question_ceiling():
    """Micro-USD, excluding the separate smoke test. No funds reserved by this module."""
    return 4 * len(list(trials())) * SOL.micros(*QUESTION_LIMITS)


@dataclass(frozen=True)
class Trial:
    case: Case
    draft: checks.Article
    arm: str
    run: int = 1

    def __post_init__(self):
        if self.case not in ROUND_TWO or self.case.name not in SETTINGS:
            raise Hold("PURPOSE_DENIED")
        if type(self.run) is not int or self.run not in (1, 2):
            raise Hold("UNKNOWN_TRIAL")
        if self.arm not in ("baseline", "candidate"):
            raise ValueError(self.arm)
        if not isinstance(self.draft, checks.Article):
            raise Hold("NO_DRAFT")
        if self.case.short == isinstance(self.draft, checks.DetailedArticle):
            raise Hold("ARTICLE_FORMAT")

    def _binding(self):
        prompt, data = self.request()
        return digest(
            encoded(
                [
                    self.case.name,
                    self.run,
                    self.arm,
                    asdict(self.draft),
                    SOL.model,
                    SOL.effort,
                    QUESTION_LIMITS,
                    digest(data),
                    prompt,
                    self._second_instruction(),
                ]
            )
        )

    def _first(self, a):
        if (
            not isinstance(a, Outcome)
            or a.binding != self._binding()
            or a.question is None
            or a.normal_hold
            or a.pair_hold
        ):
            raise Hold("PAIR_MISMATCH")
        return a.question

    def _second_instruction(self):
        instruction = _text("pair-b.txt")
        if self.arm == "candidate":
            instruction += "\n" + _text("reasons.txt")
        return instruction

    def request(self, a=None):
        """Return instructions and serialized input. Never include A's solution in B."""
        sel = self.case.selection()
        options = self.case.options("question")
        # Article/check-only flags cannot be passed to question generation.
        options.pop("detail_premises", None)
        prompt, data = paper_pilot.inputs(
            sel.event,
            "question",
            topic=sel.topic,
            criteria=claims.criteria(sel),
            draft=asdict(self.draft),
            **options,
        )
        base = (ROOT / "prompts/question.txt").read_text(encoding="utf-8")
        if not prompt.startswith(base):
            raise Hold("UNSUPPORTED_TEMPLATE")
        source_rules = prompt[len(base) :]
        if a is None:
            if self.arm == "candidate":
                prompt = _text("candidate.txt") + "\n" + source_rules
            first, second = SETTINGS[self.case.name]
            prompt += "\n" + _text("pair-a.txt").replace("{first}", first).replace(
                "{second}", second
            )
        else:
            a = self._first(a)
            situation, _ = _change(self.case, a)
            fixed = dict(topic=sel.topic, situation=situation, choices=a.choices)
            data = encoded(dict(json.loads(data), fixed=fixed))
            prompt = source_rules + "\n" + self._second_instruction()
        # Recheck after adding experimental text, including the OpenAI JSON envelope.
        wire = _http_request(
            SOL, prompt, data.decode(), QUESTION_LIMITS[1], "fixture", stage="question"
        )[1]
        if len(wire) + 512 > QUESTION_LIMITS[0]:
            raise Hold("INPUT_TOO_LARGE")
        return prompt, data

    def reply_key(self, a=None):
        """Capture alongside the request so that a replay cannot relabel an old response."""
        if a is None:
            return self._binding()
        prompt, data = self.request(a)
        return digest(encoded([self._binding(), asdict(a.question), prompt, digest(data)]))

    def assess(self, raw, *, a=None, banned=()):
        """Score ordinary validation separately from pair compatibility, even for holds."""
        sel = self.case.selection()
        binding = self.reply_key(a)
        first = a.question if a is not None else None
        hits = ()
        q = None
        try:
            result = parse_response(raw, "question")
            if first:
                exact(result, "reasons answer rationale conditions")
                situation, target = _change(self.case, first)
                result.update(topic=sel.topic, situation=situation, choices=list(first.choices))
            hits = self._overlaps(result, second=bool(first))
            q = checks.question(result, sel, banned)
            checks.check_hints(self.draft, q, sel)
        except Hold as exc:
            return Outcome(binding, q, normal_hold=exc.reason, hits=hits)
        try:
            settings, leak = _setting_checks(self.case, q, second=bool(first))
            hits += settings
            if first is None:
                _, target = _change(self.case, q)
            if leak:
                raise Hold("PAIR_REVIEW")
            if first is None and ("choices", target, "front") in hits:
                raise Hold("PAIR_HINT")
            if first is not None and q.answer[0] != target:
                raise Hold("PAIR_DECISION")
        except Hold as exc:
            return Outcome(binding, q, pair_hold=exc.reason, hits=hits)
        return Outcome(binding, q, hits=hits)

    def _overlaps(self, result, *, second):
        """Count shared choices once. Summary checks supplement production hint holds."""
        hits = []
        selection_reason = self.case.selection().reason
        summary = set(checks.grams(_compact(self.draft.summary), 10))
        for group in ("reasons",) if second else ("choices", "reasons"):
            options = result.get(group)
            if not isinstance(options, list) or len(options) != 3:
                continue
            for pos, option in enumerate(options):
                if not isinstance(option, str):
                    continue
                try:
                    checks.check_answer_hints(self.draft, option, "", selection_reason)
                except Hold as exc:
                    if exc.reason != "ANSWER_HINT":
                        raise
                    hits.append((group, pos, "front"))
                if set(checks.grams(_compact(option), 10)) & summary:
                    hits.append((group, pos, "summary"))
        return tuple(hits)


def _compact(text):
    return "".join(c for c in checks.fold(text) if c.isalnum())


def _permute(q, choices, rng):
    reasons = rng.sample(range(3), 3)
    return replace(
        q,
        choices=tuple(q.choices[i] for i in choices),
        reasons=tuple(q.reasons[i] for i in reasons),
        conditions=tuple(q.conditions[i] for i in choices),
        answer=(choices.index(q.answer[0]), reasons.index(q.answer[1])),
    )


def shuffle_question(q, *, seed):
    """Include every normally valid question, even without a successful pair."""
    rng = Random(seed)
    return _permute(q, rng.sample(range(3), 3), rng)


def shuffle_pair(a, b, *, seed):
    """Use a common choice order but independent reason permutations. Keep scoring private."""
    if a.choices != b.choices or a.topic != b.topic or a.answer[0] == b.answer[0]:
        raise Hold("PAIR_DECISION")
    rng = Random(seed)
    choices = rng.sample(range(3), 3)
    return _permute(a, choices, rng), _permute(b, choices, rng)


def blind_card(q):
    return dict(choices=q.choices, reasons=q.reasons)


def solving_card(q):
    return dict(situation=q.situation, **blind_card(q))


def smoke_key(trial):
    """Keep the unscored short rehearsal separate even if an identical draft recurs."""
    if trial.case.name != "record-a" or trial.run != 1:
        raise Hold("PURPOSE_DENIED")
    return digest(encoded(["smoke", trial.reply_key()]))


def question_preflight(*, approved, smoke_draft, smoke_replies, available_micros, drafts, banned):
    """Offline ceiling check only. Live runs also require normal ledger reservations."""
    if (
        approved is not True
        or not isinstance(smoke_replies, dict)
        or set(smoke_replies) != {"baseline", "candidate"}
    ):
        raise Hold("PURPOSE_DENIED")
    if type(available_micros) is not int or available_micros < question_ceiling():
        raise Hold("BUDGET_BLOCKED")
    case = next(c for c in ROUND_TWO if c.name == "record-a")
    for arm, reply in smoke_replies.items():
        row = Trial(case, smoke_draft, arm)
        checks.article(asdict(smoke_draft), case.selection(), banned)
        if (
            not isinstance(reply, SavedReply)
            or reply.request_key != smoke_key(row)
            or reply.finish != "COMPLETED"
        ):
            raise Hold("SMOKE_FAILED")
        result = row.assess(reply.raw, banned=banned)
        if result.normal_hold or result.pair_hold:
            raise Hold("SMOKE_FAILED")
    # Keep the denominator at eight. A missing or oversize draft cannot be replaced.
    possible = {"baseline": 0, "candidate": 0}
    for (_, _, arm), row in comparison_plan(drafts, banned=banned):
        possible[arm] += int(isinstance(row, Trial))
    if possible["candidate"] < 7:
        raise Hold("INSUFFICIENT_PAIRS")
    return possible


@dataclass(frozen=True)
class SavedReply:
    request_key: str
    raw: str | None
    finish: str

    def __post_init__(self):
        if self.finish not in ("COMPLETED", "OUTPUT_LIMIT", "FILTERED", "INCOMPLETE", "UNKNOWN"):
            raise Hold("INVALID_FINISH")


def _replay(trial, reply, banned, a=None):
    if not isinstance(reply, SavedReply) or reply.request_key != trial.reply_key(a):
        raise Hold("PAIR_MISMATCH")
    if reply.finish != "COMPLETED":
        return Outcome(reply.request_key, None, normal_hold="INCOMPLETE_RESPONSE")
    return trial.assess(reply.raw, a=a, banned=banned)


def score_replies(drafts, replies, *, banned):
    """Replay local responses, never send a request. Each unrun slot remains visible."""
    plan = dict(comparison_plan(drafts, banned=banned))
    if set(replies) - set(plan):
        raise Hold("UNKNOWN_TRIAL")
    rows = {}
    for key, trial in plan.items():
        raw_a, raw_b = replies.get(key, (None, None))
        row = dict(a="UNRUN", change="UNRUN", b="UNRUN", decision="UNRUN")
        rows[key] = row
        if isinstance(trial, str):
            row["a" if trial == "INPUT_TOO_LARGE" else "draft"] = trial
            if raw_a is not None or raw_b is not None:
                raise Hold("PAIR_MISMATCH")
            continue
        if raw_a is None:
            if raw_b is not None:
                raise Hold("PAIR_MISMATCH")
            continue
        a = _replay(trial, raw_a, banned)
        row.update(a=a.normal_hold or "OK", a_hits=a.hits, a_finish=raw_a.finish)
        if not a.normal_hold:
            row["change"] = a.pair_hold or "OK"
        if row["change"] == "OK":
            try:
                trial.request(a)
            except Hold as exc:
                if exc.reason != "INPUT_TOO_LARGE":
                    raise
                if raw_b is not None:
                    raise Hold("PAIR_MISMATCH") from exc
                row["b"] = exc.reason
                continue
        if raw_b is None:
            continue
        b = _replay(trial, raw_b, banned, a)
        row.update(b=b.normal_hold or "OK", b_hits=b.hits, b_finish=raw_b.finish)
        if not b.normal_hold:
            row["decision"] = b.pair_hold or "OK"
    return rows


def summarize(rows):
    """Structural diagnostics only. No automatic approval of semantic correctness."""
    if set(rows) != set(dict(comparison_plan({}, banned=()))):
        raise Hold("INCOMPLETE_PLAN")
    return {
        arm: {
            stage: sum(row[stage] == "OK" for key, row in rows.items() if key[2] == arm)
            for stage in ("a", "change", "b", "decision")
        }
        for arm in ("baseline", "candidate")
    }
