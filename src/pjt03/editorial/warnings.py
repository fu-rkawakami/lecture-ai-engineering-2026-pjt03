"""Review references for structurally validated six-field drafts only."""

import re

from pjt03.editorial.calendar_dates import DATE
from pjt03.editorial.checks import NUMBER, quantities
from pjt03.editorial.numeric_notation import INTERVAL_SPAN

# Match the original text for display. Unlike comparison copies it still has separators.
_DISPLAY_NUMBER = NUMBER.pattern.replace(r"\d+", r"\d+(?:,\d{3})*", 1)
_DISPLAY = re.compile(rf"{DATE.pattern}|{INTERVAL_SPAN.pattern}|{_DISPLAY_NUMBER}", re.I)
_WIDE = str.maketrans("０１２３４５６７８９，．％＄＋－", "0123456789,.%$+-")


def number_spans(text, missing=None):
    spans = []
    for m in _DISPLAY.finditer(text.translate(_WIDE)):
        end = m.start() + len(m[0].rstrip())
        if missing is None or quantities(text[m.start() : end]) & missing:
            spans.append([m.start(), end])
    return spans


def warning(i, issue, missing, claims, sources):
    """Store offsets, source tags and claim indices, never a second copy of the text."""
    category = issue.detail["category"]
    code = {"不足": "FACT_SHORTAGE", "前提不足": "PREMISE_SHORTAGE"}.get(category)
    if not missing and not code:
        return None
    claim = claims[i]
    cited = [i]
    if missing and claim.kind == "fact":
        facts = [
            j for j, c in enumerate(claims) if c.sentence == claim.sentence and c.kind == "fact"
        ]
        if all(claims[j].verdict == "一致" for j in facts):
            cited = facts
    citations = dict.fromkeys(u.tag for j in cited for u in sources[j])
    refs = dict.fromkeys(u.tag for j in claim.premise_ids for u in sources[j])
    result = dict(claim=i, code=code or "NUMBER_MISMATCH", citations=list(citations), spans=[])
    if missing:
        result.update(category=category, spans=number_spans(claim.text, missing))
        if category == "OUTSIDE_EVIDENCE":
            for tag in getattr(issue, "category", "").split(":")[1:]:
                if tag not in citations:
                    refs[tag] = None
    return dict(result, references=list(refs))
