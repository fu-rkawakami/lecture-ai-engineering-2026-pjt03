"""Numeric notation in folded comparison copies. Never edit an article or its offsets."""

import re

# Only simple, ascending measurements. In particular, do not infer intervals
# from a single hyphen, a model ID, an exponent, a date or an arithmetic expression.
INTERVAL_SPAN = re.compile(
    r"(?<![a-z0-9_.$+*/=^−-])(?P<lo>[0-9]+(?:\.[0-9]+)?)(?P<first>%)?"
    r"(?P<sep>--|〜|~|–)(?P<hi>[0-9]+(?:\.[0-9]+)?)(?P<last>%)?"
    r"(?![a-z0-9_%+*/=^−-]|\.[0-9])"
)
_METRIC = re.compile(
    r"(?:\b(?:score|accuracy|recall|precision|auc|f1|ratio|correlation|range|interval)"
    r"(?: (?:of|is|was|from))?|(?:スコア|精度|再現率|適合率|相関係数|範囲|区間)[はがをにで]?)"
    r"[ \t:=、]*$"
    r"|(?<![a-z0-9_])(?:\$ρ\$|ρ)[ \t]*=[ \t]*$"
)
_MINUS = re.compile(r"(?:\$-\$|−)[ \t]*(?=[0-9])")
# Protect the original positions even though the comparison copy may be shorter.
SIGNED_AMOUNT = re.compile(r"(?:\$-\$|−)[ \t]*[0-9]+(?:\.[0-9]+)?")


def decimal(value):
    """Compare exact decimals without rounding or converting through floats."""
    return value.rstrip("0").rstrip(".") if "." in value else value


def measurement(match, unit):
    n = match["amount"]
    if "." not in n:
        return n
    if unit or _METRIC.search(match.string[: match.start()]):
        return decimal(n)
    return n


def _interval(match):
    lo, hi = match["lo"], match["hi"]
    if match["first"] and not match["last"]:
        return None
    if not match["last"] and not _METRIC.search(match.string[: match.start()]):
        # A standalone pair of fractions in a list / confidence interval.
        before = match.string[: match.start()].rstrip()
        after = match.string[match.end() :].lstrip()
        if not (
            lo.startswith("0.")
            and hi.startswith("0.")
            and (not before or before[-1] in "(:,;[、")
            and (not after or after[0] in ".,;)]:、。")
        ):
            # Preserve explicit ranges outside the supported metric contexts.
            # Their endpoints and trailing unit must still match independently.
            if match["sep"] != "--":
                return lo, hi, ""
            return None

    # Compare decimal parts as strings, including arbitrarily long mantissas.
    def key(value):
        integer, _, fraction = value.partition(".")
        integer = integer.lstrip("0")
        return len(integer), integer, fraction.rstrip("0")

    if key(lo) >= key(hi):
        return None
    return decimal(lo), decimal(hi), match["last"] or ""


def intervals(text):
    return {pair for m in INTERVAL_SPAN.finditer(text) if (pair := _interval(m))}


def normalize_measurements(text):
    def replace(m):
        pair = _interval(m)
        if not pair:
            # An ambiguous double hyphen must not supply a negative upper bound.
            return " " if m["sep"] == "--" else m[0]
        lo, hi, unit = pair
        return f"{lo}{unit}〜{hi}{unit}"

    return _MINUS.sub("-", INTERVAL_SPAN.sub(replace, text))


def interval_mismatches(claim, source):
    """A list of matching endpoints cannot justify an invented or reversed range."""
    missing = set()
    cited = intervals(source)
    for match in INTERVAL_SPAN.finditer(claim):
        pair = _interval(match)
        if pair is None or pair not in cited:
            missing.add((match["hi"], match["last"] or ""))
    return missing
