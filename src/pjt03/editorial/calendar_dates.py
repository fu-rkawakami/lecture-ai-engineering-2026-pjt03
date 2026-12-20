"""Treat complete dates as indivisible evidence without changing the source offsets."""

import re
from datetime import date

_MONTHS = {
    alias: month
    for month, name in enumerate(
        "january february march april may june july august september october november december".split(),
        start=1,
    )
    for alias in (name, name[:3])
}
_MONTH = "(?:" + "|".join(_MONTHS) + r")\.?"
# Inputs are already NFKC/casefolded. Never bridge separate lines of evidence.
DATE = re.compile(
    r"(?<![a-z0-9_.+-])(?:"
    r"(?P<jp>[0-9]{4}年[0-9]{1,2}月[0-9]{1,2}日)(?!間|目)"
    r"|(?P<iso>[0-9]{4}-[0-9]{2}-[0-9]{2})(?![a-z0-9]|[.][0-9])"
    rf"|(?P<mdy>{_MONTH}[ \t]+[0-9]{{1,2}},?[ \t]+[0-9]{{4}})(?![a-z0-9])"
    rf"|(?P<dmy>[0-9]{{1,2}}[ \t]+{_MONTH}[ \t]+[0-9]{{4}})(?![a-z0-9])"
    r")"
)


def separate_dates(text: str) -> tuple[str, set[tuple[str, str]]]:
    """Mask dates before counting amounts. Invalid dates cannot support a claim."""
    values = set()

    def extract(match):
        parts = re.findall(r"[0-9]+|[a-z]+", match[0])
        if match.lastgroup == "mdy":
            month, day, year = parts
        elif match.lastgroup == "dmy":
            day, month, year = parts
        else:
            year, month, day = parts
        try:
            value = date(int(year), _MONTHS[month] if month in _MONTHS else int(month), int(day))
        except ValueError:
            values.add((match[0], "無効日付"))
        else:
            values.add((value.isoformat(), "日付"))
        return " "

    return DATE.sub(extract, text), values
