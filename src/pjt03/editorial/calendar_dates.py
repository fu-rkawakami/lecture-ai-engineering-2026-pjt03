"""Treat complete dates as indivisible evidence."""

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
# The same spans mask numeric tokens. Keep malformed calendar + duration
# combinations together, including the suffix after 日.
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


def year_months(text: str) -> set[tuple[str, str]]:  # A first day keeps every date rule.
    text = re.sub(r"(?<![a-z\d_.+-])(\d{4})-(\d\d)(?![a-z\d-]|\.\d)", r"\1年\2月", text)
    text = DATE.sub(lambda m: f"1 {m[0]} 1日" if m.lastgroup == "partial" else m[0], text)
    return {(day[:7], unit) for day, unit in separate_dates(text)[1] if unit == "日付"}


_ROLE = re.compile(
    r"([一-龯々]{0,12})(開始日|締切日|終了日|公開日|更新日)[ \t]*(?:は|が|を|:)[ \t]*$"
)


def _labeled_dates(text):
    for match in DATE.finditer(text):
        label = _ROLE.search(text, max(0, match.start() - 48), match.start())
        if label:
            for value, unit in separate_dates(match[0])[1] | year_months(match[0]):
                if unit == "日付":
                    yield label[1], label[2], value


def conflicting_dates(claim: str, source: str) -> set:
    """A date present under a different explicit label cannot replace the cited one."""
    stated = list(_labeled_dates(claim))
    if not stated:
        return set()
    evidence = set(_labeled_dates(source))
    dates = {value for _, _, value in evidence}
    conflicts = set()
    for prefix, role, day in stated:
        # Distinguish 受付開始日 from 審査開始日 when the same compound exists.
        exact = {v for p, r, v in evidence if prefix and p == prefix and r == role}
        allowed = exact or {v for _, r, v in evidence if r == role}
        if allowed and day in dates and day not in allowed:
            conflicts.add((day, "日付"))
    return conflicts
