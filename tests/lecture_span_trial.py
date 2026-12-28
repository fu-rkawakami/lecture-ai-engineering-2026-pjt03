"""Offline #44 probe: compare numeric ends with exact text, never repair stored answers."""

import json
from dataclasses import dataclass

from lecture_check_trial import GRANTS, LIMITS, MARGIN, CheckTrial, fixture_hash

from pjt03.adapters.models import _http_request
from pjt03.common.config import Hold, digest, encoded
from pjt03.editorial import claims
from pjt03.editorial.response import parse_response
from pjt03.run_control.costs import LUNA

END_RULE = "end は文頭からの区間終了位置（Unicode文字数、末尾は null）。"
SPAN_RULE = (
    "span には、この主張に対応する原文を一字も変えずに入れる。"
    "同じ文の span を順に連結すると、その文の text と完全に一致するようにする。"
    "空白や句読点も一度ずつ含める。主張が一つなら文全体を入れる。"
)


def to_ends(sentences, items):
    """Consume each literal from the current cursor. Never search ahead or infer a gap."""
    if type(items) is not list or not items:
        raise Hold("UNCHECKED_TEXT")
    converted = []
    pos = offset = 0
    for item in items:
        if type(item) is not dict or "end" in item:
            raise Hold("INVALID_OUTPUT")
        number = item.get("sentence")
        span = item.get("span")
        if (
            type(number) is not int
            or number != pos
            or pos >= len(sentences)
            or type(span) is not str
            or not span.strip()
        ):
            raise Hold("UNCHECKED_TEXT")
        text = sentences[pos]["text"]
        if not text.startswith(span, offset):
            raise Hold("UNCHECKED_TEXT")
        offset += len(span)
        final = offset == len(text)
        claim = item.copy()
        del claim["span"]
        claim["end"] = None if final else offset
        converted.append(claim)
        if final:
            pos += 1
            offset = 0
    if pos != len(sentences):
        raise Hold("UNCHECKED_TEXT")
    return converted


def _wire(prompt, data, arm):
    if arm == "span":
        if prompt.count(END_RULE) != 1:
            raise Hold("UNSUPPORTED_TEMPLATE")
        prompt = prompt.replace(END_RULE, SPAN_RULE)
    wire = json.loads(
        _http_request(LUNA, prompt, data.decode(), LIMITS[1], "fixture", stage="check")[1]
    )
    if wire.get("input") != [
        {"role": "developer", "content": prompt},
        {"role": "user", "content": data.decode()},
    ]:
        raise Hold("UNSUPPORTED_TEMPLATE")
    if arm == "span":
        schema = wire["text"]["format"]["schema"]["properties"]["claims"]["items"]
        props = schema["properties"]
        if (
            "span" in props
            or props.get("end") != {"type": ["integer", "null"]}
            or sorted(schema["required"]) != sorted(props)
        ):
            raise Hold("UNSUPPORTED_TEMPLATE")
        schema["properties"] = {
            ("span" if k == "end" else k): ({"type": "string"} if k == "end" else v)
            for k, v in props.items()
        }
        schema["required"] = ["span" if k == "end" else k for k in schema["required"]]
    body = json.loads(data)
    body["reference"] = digest(encoded(["span-pair-v1", arm, wire]))
    wire["input"][1]["content"] = encoded(body).decode()
    raw = json.dumps(wire, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(raw) + MARGIN > LIMITS[0]:
        raise Hold("INPUT_TOO_LARGE")
    return raw


@dataclass(frozen=True)
class SpanPair:
    trial: CheckTrial
    expected: str

    def _prepare(self):
        t = self.trial
        if t.arm != "original":
            raise Hold("PURPOSE_DENIED")
        prompt, data, reference, detail = t._request()
        if fixture_hash(t.case, t.draft, t.run) != self.expected:
            raise Hold("REVISION_MISMATCH")
        return {a: _wire(prompt, data, a) for a in ("end", "span")}, reference, detail

    def payloads(self):
        """Return both final JSON payloads or neither, without transport or credentials."""
        return self._prepare()[0]

    def _receipt(self, arm, finish, sent_digest):
        prepared = self._prepare()
        pair, _, _ = prepared
        if arm not in pair or sent_digest != digest(pair[arm]):
            raise Hold("REVISION_MISMATCH")
        if finish not in ("COMPLETED", "OUTPUT_LIMIT"):
            raise Hold("INCOMPLETE_RESPONSE")
        return prepared

    def verify(self, arm, raw, *, finish, sent_digest):
        prepared = self._receipt(arm, finish, sent_digest)
        if finish == "OUTPUT_LIMIT":
            raise Hold(finish)
        return self._verify(arm, raw, prepared)

    def _verify(self, arm, raw, prepared):
        pair, reference, detail = prepared
        source = json.loads(json.loads(pair[arm])["input"][1]["content"])
        reply = parse_response(raw, "check")
        if reply.get("reference") != source["reference"]:
            raise Hold("REVISION_MISMATCH")
        if arm == "span":
            reply["claims"] = to_ends(source["sentences"], reply.get("claims"))
        # Keep the regular, exhaustive checks for numeric boundaries, evidence and premises.
        claims.verify_claims(
            self.trial.draft,
            self.trial.case.selection(),
            GRANTS,
            dict(reply, reference=reference),
            lesson_trial=True,
            detail_premises=detail,
        )
        return source["reference"]

    def classify(self, arm, raw, *, finish, sent_digest):
        status, reason, _ = self.diagnose(arm, raw, finish=finish, sent_digest=sent_digest)
        return status, reason

    def diagnose(self, arm, raw, *, finish, sent_digest):
        """Keep first-verdict evidence for independent review, never the judge's prose."""

        prepared = self._receipt(arm, finish, sent_digest)
        if finish == "OUTPUT_LIMIT":
            return "limit", finish, None
        try:
            self._verify(arm, raw, prepared)
        except claims.PremiseGap as exc:
            return "invalid", exc.detail["category"], None
        except claims.EvidenceGap as exc:
            return "invalid", exc.category, None
        except claims.JudgeHold as exc:
            detail = dict(exc.detail)
            receipt = digest(
                encoded([self.expected, arm, sent_digest, digest(raw.encode()), detail])
            )
            return "negative", exc.reason, dict(detail=detail, receipt=receipt)
        except claims.NumberMismatch as exc:
            return "numeric", exc.reason, None
        except Hold as exc:
            if exc.reason == "REVISION_MISMATCH":
                raise
            return "invalid", exc.reason, None
        return "positive", "OK", None


def compare_spans(rows, *, expected, verified_reasons=frozenset()):
    """Diagnostic only. Negative controls must be checked for the *specific* missing evidence."""
    if (
        not isinstance(verified_reasons, (set, frozenset))
        or any(expected.get(k) != "negative" for k in verified_reasons)
        or len(expected) != 15
        or list(expected.values()).count("negative") != 5
        or list(expected.values()).count("review") != 10
    ):
        raise Hold("UNKNOWN_TRIAL")
    valid = {"positive", "negative", "numeric"}
    pending = set(expected)
    gained, dropped, new_passes = [], [], []
    limits = dict(end=0, span=0)
    missed, relaxed, lost = [], [], []
    for key, control, span in rows:
        if key not in pending:
            raise Hold("REVISION_MISMATCH")
        pending.remove(key)
        if not {control, span} <= valid | {"limit", "invalid"}:
            raise Hold("INCOMPLETE_RESPONSE")
        limits["end"] += control == "limit"
        limits["span"] += span == "limit"
        if control not in valid and span in valid:
            gained.append(key)
            if span == "positive":
                new_passes.append(key)
        if control in valid and span not in valid:
            dropped.append(key)
        if expected[key] == "negative" and (span != "negative" or key not in verified_reasons):
            missed.append(key)
        if control in ("negative", "numeric") and span == "positive":
            relaxed.append(key)
        if expected[key] == "review" and control == "positive" and span != "positive":
            lost.append(key)
    if pending:
        raise Hold("INCOMPLETE_RESPONSE")
    return dict(
        gain=len(gained),
        loss=len(dropped),
        gained=gained,
        dropped=dropped,
        new_passes=new_passes,
        limits=limits,
        missed=missed,
        relaxed=relaxed,
        lost=lost,
        review_only=len(gained) > len(dropped) and not (missed or relaxed or lost),
    )
