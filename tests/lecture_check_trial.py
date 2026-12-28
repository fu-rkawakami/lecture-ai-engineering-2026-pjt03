"""Offline only. Compare hints about claim boundaries on fixed fictional drafts."""

import json
from dataclasses import asdict, dataclass

from lecture_cases import Case
from lecture_round_two import ROUND_TWO

from pjt03.adapters.models import _http_request
from pjt03.common.config import Hold, digest, encoded
from pjt03.editorial import checks, claims, mechanisms
from pjt03.editorial.bulletin_policy import check_detail
from pjt03.editorial.calendar_dates import DATE
from pjt03.editorial.numeric_notation import INTERVAL_SPAN, SIGNED_AMOUNT
from pjt03.editorial.response import parse_response
from pjt03.editorial.selection import fold
from pjt03.run_control.costs import LUNA

LIMITS = (12288, 8192)
MARGIN = 512
GRANTS = ("fixture",)
ARMS = ("original", "offsets")
OFFSETS = (
    "end_notes は各 sentence の順に [原文の文字数, 区切りの候補]。"
    "候補は文頭から読点直後までの文字数。主張の切れ目に合うときだけ使う。"
    "読点ごとに切らず、候補がなくても複数の主張は分ける。各 sentence の最後の主張の end は必ず null。"
)


def end_notes(text):
    """Offsets count original code points, including any characters changed by folding."""
    normalized = fold(text)
    spans = [
        m.span()
        for pattern in (DATE, checks.NUMBER, SIGNED_AMOUNT, INTERVAL_SPAN)
        for m in pattern.finditer(normalized)
    ]
    ends = []
    blank = " 、，,。？！!?」』）】〉》”’)]}\t\r\n　"
    for i, char in enumerate(text, 1):
        if char not in "、，," or not text[i:].strip(blank):
            continue
        if not text[ends[-1] if ends else 0 : i - 1].strip(blank):
            continue
        if i > 1 and text[i - 2].isdecimal() and text[i].isdecimal():
            continue
        pos = len(fold(text[:i]))
        if not any(start < pos < end for start, end in spans):
            ends.append(i)
    return [len(text), ends]


@dataclass(frozen=True)
class CheckTrial:
    case: Case
    draft: checks.Article
    arm: str
    run: int

    def _request(self):
        if self.case not in ROUND_TWO or self.arm not in ARMS:
            raise Hold("PURPOSE_DENIED")
        if type(self.run) is not int or self.run not in (1, 2):
            raise Hold("UNKNOWN_TRIAL")
        sel = self.case.selection()
        if not mechanisms.lookup(sel):
            raise Hold("TOPIC_REVIEW")
        if not isinstance(self.draft, checks.Article):
            raise Hold("NO_DRAFT")
        if self.case.short == isinstance(self.draft, checks.DetailedArticle):
            raise Hold("ARTICLE_FORMAT")
        values = asdict(self.draft)
        if self.case.name.startswith("bulletin-"):
            check_detail(values)
        if checks.article(values, sel, ()) != self.draft:
            raise Hold("INVALID_OUTPUT")
        parts = claims.sentences(self.draft)
        prompt, raw = self.case.request(
            "check",
            lesson_trial=sel,
            reference=claims.reference(sel, self.draft, GRANTS),
            criteria=claims.criteria(sel, self.draft),
            sentences=parts,
        )
        body = json.loads(raw)
        detail = self.case.options("check").get("detail_premises", False)
        if self.arm != "original":
            body["end_notes"] = [end_notes(part["text"]) for part in parts]
            prompt += "\n" + OFFSETS
        # Also bind the control. A reply from another slot cannot be scored here.
        original = body["reference"]
        body["reference"] = digest(
            encoded(
                ["check-trial-v1", self.arm, self.run, asdict(LUNA), LIMITS, detail, prompt, body]
            )
        )
        data = encoded(body)
        wire = _http_request(LUNA, prompt, data.decode(), LIMITS[1], "fixture", stage="check")[1]
        if len(wire) + MARGIN > LIMITS[0]:
            raise Hold("INPUT_TOO_LARGE")
        return prompt, data, original, detail

    def request(self):
        prompt, data, _, _ = self._request()
        return prompt, data

    def verify(self, raw, *, finish):
        if finish != "COMPLETED":
            raise Hold("INCOMPLETE_RESPONSE")
        return self._verify(raw, self._request())

    def _verify(self, raw, request):
        _, data, original, detail = request
        reply = parse_response(raw, "check")
        if reply.get("reference") != json.loads(data)["reference"]:
            raise Hold("REVISION_MISMATCH")
        # Keep the existing semantic and structural checks. Never export an ordinary proof.
        claims.verify_claims(
            self.draft,
            self.case.selection(),
            GRANTS,
            dict(reply, reference=original),
            lesson_trial=True,
            detail_premises=detail,
        )
        return reply["reference"]

    def classify(self, raw, *, finish, sent_reference):
        """Use the reference from the request receipt even when there is no reply body."""
        if finish not in ("COMPLETED", "OUTPUT_LIMIT"):
            raise Hold("INCOMPLETE_RESPONSE")
        request = self._request()
        if json.loads(request[1])["reference"] != sent_reference:
            raise Hold("REVISION_MISMATCH")
        if finish == "OUTPUT_LIMIT":
            return "limit", finish
        try:
            self._verify(raw, request)
        except claims.PremiseGap as exc:
            return "invalid", exc.detail["category"]
        except claims.JudgeHold as exc:
            return "negative", exc.reason
        except claims.NumberMismatch as exc:
            return "numeric", exc.reason
        except Hold as exc:
            if exc.reason == "REVISION_MISMATCH":
                raise
            return "invalid", exc.reason
        return "positive", "OK"


def fixture_hash(case, draft, run):
    """Pin the original draft generation number, independent of check order."""
    if type(run) is not int or run not in (1, 2):
        raise Hold("UNKNOWN_TRIAL")
    return digest(encoded([case.name, run, claims.reference(case.selection(), draft, GRANTS)]))


def prepare_pair(case, draft, run, *, expected):
    """Preflight both arms or return neither. Pin expected before generating any requests."""
    if fixture_hash(case, draft, run) != expected:
        raise Hold("REVISION_MISMATCH")
    return {arm: CheckTrial(case, draft, arm, run).request() for arm in ARMS}


def compare_pairs(rows, *, expected):
    """Use the predeclared 15 fixture hashes. Each row is (hash, original, offsets)."""
    valid = {"positive", "negative", "numeric"}
    classes = valid | {"invalid", "limit"}
    pending = set(expected)
    if len(pending) != 15 or len(expected) != 15:
        raise Hold("UNKNOWN_TRIAL")
    gain = loss = regress = 0
    for key, original, offsets in rows:
        if key not in pending:
            raise Hold("REVISION_MISMATCH")
        pending.remove(key)
        if original not in classes or offsets not in classes:
            raise Hold("INCOMPLETE_RESPONSE")
        gain += original not in valid and offsets in valid
        loss += original in valid and offsets not in valid
        regress += original == "positive" and offsets != "positive"
    if pending:
        raise Hold("INCOMPLETE_RESPONSE")
    return dict(gain=gain, loss=loss, regress=regress, retain=gain > loss and regress == 0)
