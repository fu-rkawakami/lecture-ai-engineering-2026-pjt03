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
_MONTHS["sept"] = 9
_MONTH = "(?:" + "|".join(_MONTHS) + r")\.?"
_YEAR = r"[0-9]{4}[ \t]*年[ \t]*(?:の[ \t]*)?"
_JP_MONTH = r"[0-9]{1,2}[ \t]*月[ \t]*"
_DAY = r"[0-9]{1,2}[ \t]*日"
# The same spans guard judge splits and mask numeric tokens. Keep malformed
# calendar + duration combinations together, including the suffix after 日.
DATE = re.compile(
    r"(?<![a-z0-9_.+-])(?:"
    rf"(?P<invalid>(?:{_YEAR})?{_JP_MONTH}{_DAY}[ \t]*(?:間(?![際近])|目(?![処途標安前])))"
    rf"|(?P<jp>{_YEAR}{_JP_MONTH}{_DAY})"
    r"|(?P<iso>[0-9]{4}-[0-9]{2}-[0-9]{2})(?![a-z0-9]|[.][0-9])"
    rf"|(?P<mdy>{_MONTH}[ \t]+[0-9]{{1,2}},?[ \t]+[0-9]{{4}})(?![a-z0-9])"
    rf"|(?P<dmy>[0-9]{{1,2}}[ \t]+{_MONTH}[ \t]+[0-9]{{4}})(?![a-z0-9])"
    rf"|(?P<partial>{_JP_MONTH}{_DAY}|{_YEAR}[0-9]{{1,2}}[ \t]*月"
    rf"|{_MONTH}[ \t]+(?:[0-9]{{1,2}}|[0-9]{{4}})(?![a-z0-9])"
    rf"|[0-9]{{1,2}}[ \t]+{_MONTH}(?![a-z0-9]))"
    r")"
)


def separate_dates(text: str) -> tuple[str, set[tuple[str, str]]]:
    """Mask dates before counting amounts. Invalid dates cannot support a claim."""
    values = set()

    def extract(match):
        if match.lastgroup in ("partial", "invalid"):
            # A missing year must not be invented, even if month and day occur
            # elsewhere in the cited evidence as unrelated amounts.
            values.add((match[0], "無効日付"))
            return " "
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
