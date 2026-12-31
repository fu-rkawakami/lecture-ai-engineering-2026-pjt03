"""Split the evidence into tagged units so the independent reader only copies tags."""

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from pjt03.editorial.selection import Hold

_PAIRS = {"「": "」", "『": "』", "（": "）", "(": ")", "“": "”", '"': '"', "`": "`"}
_CLOSERS = "」』）)”’'\"]］】"
_STOPS = re.compile(r"[。！？.!?]+")
_START = re.compile(r"[A-Z0-9Ａ-Ｚ０-９\"'“‘「『ぁ-ゖァ-ヺ一-鿿々]")
_ABBREVIATION = re.compile(
    r"(?<![A-Za-z])(?:[A-Z]|e\.g|i\.e|[ap]\.m|etc|vs|cf|al|figs?|eqs?|sec|nos?|vol|pp|approx|ver"
    r"|dr|mr|mrs|ms|prof|st|inc|ltd|corp|co|jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec)$",
    re.IGNORECASE,
)
_ITEM_NUMBER = re.compile(r"\s*(?:[-*•・]\s*)?\d+")
# Skip fenced code. Then find newlines inside a sentence, with "," or a clear start after them.
_WRAPPED = re.compile(
    r"^[^\S\n]*(?P<code>```|~~~)[^`\n]*\n(?s:.*?)(?:^[^\S\n]*(?P=code)|\Z)|^(?!\s*(?:#|---|===))[^|\n]*"
    r"(?:(?P<comma>[,、])|[^\s|。！？.!?:;：；*_`」』）)”’'\"\]］】][*_`」』）)”’'\"\]］】]*)[^\S\n]*\n"
    r"(?=[^\S\n]*+(?![-*+]\s|[•・◦‣①-⑳#]|---|===|```|~~~|[(（]?(?:\d{1,3}|[a-z])(?:[.)]\s|[．）])|\(\d{1,3}\))"
    r"(?(comma)\S|(?:[a-z0-9(\[`]|\*\*))[^|\n]*$)",
    re.MULTILINE,
)


@dataclass(frozen=True)
class Unit:
    """text is exactly facts[fact][start:end], including the surrounding spaces."""

    tag: str
    fact: int
    start: int
    end: int
    text: str


@dataclass(frozen=True)
class Line:
    tag: str
    sentence: int
    field: str
    text: str


def _cuts(line: str) -> Iterator[int]:
    """Yield only certain sentence starts. An unclosed bracket keeps the rest whole."""
    open_pairs: list[str] = []
    i = 0
    while i < len(line):
        char = line[i]
        top = open_pairs[-1] if open_pairs else ""
        stop = _STOPS.match(line, i)
        if not stop:
            if char == top:
                open_pairs.pop()
            elif top != "`" and char in _PAIRS:
                open_pairs.append(_PAIRS[char])
            i += 1
            continue
        i = stop.end()
        enclosed = False
        while i < len(line) and line[i] in _CLOSERS:
            if open_pairs and line[i] == open_pairs[-1]:
                open_pairs.pop()
                enclosed = True
            elif open_pairs or line[i] == '"':
                break
            i += 1
        following = len(line) - len(line[i:].lstrip())
        if open_pairs or following == len(line):
            continue
        if not enclosed and re.search("[。！？]", stop[0]):
            yield following
        elif (
            following > i
            and _START.match(line, following)
            # A quotation can continue as 「…。」 と述べた, so a particle is not a new sentence.
            and not (enclosed and "ぁ" <= line[following] <= "ゖ")
            and not _ABBREVIATION.search(line[max(0, stop.start() - 12) : stop.start()])
            and not _ITEM_NUMBER.fullmatch(line, 0, stop.start())
        ):
            yield following


def split_source(facts: Iterable[str]) -> tuple[Unit, ...]:
    units: list[Unit] = []
    for number, fact in enumerate(facts):
        cuts, offset, end = [], 0, 0
        wraps = {match.end() for match in _WRAPPED.finditer(fact) if not match["code"]}
        for line in fact.splitlines(keepends=True):
            end += len(line)
            if end not in wraps:
                cuts += [*(offset + cut for cut in _cuts(fact[offset:end])), end]
                offset = end
        # Blank lines join the next unit, or the last one at the end of the fact.
        ends = [end for end in cuts if fact[end:].strip()] + [len(fact)]
        first, start = len(units), 0
        for end in ends:
            if fact[start:end].strip():
                units.append(Unit(f"S{len(units) + 1:03}", number, start, end, fact[start:end]))
                start = end
        if "".join(unit.text for unit in units[first:]) != fact:
            raise Hold("MATERIAL_UNAVAILABLE")
    return tuple(units)


def tag_sentences(rows: Iterable[dict]) -> tuple[Line, ...]:
    """Take claims.sentences(draft) unchanged: repairs rely on its sentence numbers."""
    return tuple(Line(f"A{i:02}", **row) for i, row in enumerate(rows, 1))


def find[T: (Unit, Line)](items: Iterable[T], tag: object) -> T | None:
    """Match exactly. Never repair a tag that the reader copied incorrectly."""
    return next((item for item in items if item.tag == tag), None)


def check_input(units: Iterable[Unit], lines: Iterable[Line]) -> dict[str, list[list[str]]]:
    return dict(
        facts=[[unit.tag, unit.text.strip()] for unit in units],
        sentences=[[line.tag, line.field, line.text] for line in lines],
    )
