"""Private, read-only data source for the developer's loopback reader."""

import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from pjt03.common.clock import JST
from pjt03.common.config import digest, encoded
from pjt03.editorial.saved_papers import Paper, check_draft, checked_rows
from pjt03.editorial.selection import ROOT, Hold, fold


@dataclass(frozen=True)
class Draft:
    """A local inspection copy. Has no approval, publishing or notification methods."""

    key: str
    report: Paper
    article_id: str
    question_id: str
    published_at: datetime  # The snapshot date in the private list, never a release date.
    current: Callable[[], bool]

    @property
    def current_question(self):
        return self.question_id

    def visible(self, now):
        return self.current()

    def can_answer(self, now):
        return self.report.question is not None and self.visible(now)


class DraftShelf:
    def __init__(self, papers: Path, report: Path):
        files = [p.resolve(strict=True) for p in (papers, report)]
        if any(p.is_relative_to(ROOT) or not p.is_file() for p in files):
            raise Hold("PURPOSE_DENIED")
        inputs = [p.read_bytes() for p in files]
        fingerprints = [digest(raw) for raw in inputs]

        def current():
            try:
                return all(
                    not p.is_symlink() and digest(p.read_bytes()) == expected
                    for p, expected in zip(files, fingerprints, strict=True)
                )
            except OSError:
                return False

        batch, result = map(json.loads, inputs)
        if result["result"] != "FINISHED":
            raise Hold("NOT_READY")
        pairs = checked_rows(batch, result)
        self._load(pairs, result, current)

    def _load(self, pairs, result, current):
        at = datetime.fromisoformat(result["started_at"])
        if at.tzinfo is None:
            raise Hold("INVALID_DATE")
        entries = []
        for event, row in pairs:
            # Never show held drafts, partial exercises or the remaining candidates.
            if row["status"] != "DRAFT" or "question" not in row:
                continue
            paper = check_draft(event, row, result["policy"])
            story = event.lead
            exact = replace(story, url="https://arxiv.org/abs/" + story.version)
            source_event = replace(event, stories=(exact,))
            paper = replace(
                paper,
                event=source_event,
                selection=replace(paper.selection, event=source_event),
            )
            key = digest(encoded(["private", event.event_id]))
            version = digest(encoded([key, row["proof"]["reference"]]))
            quiz = digest(encoded([version, row["question"]]))
            entries.append((int(row["rank"]), Draft(key, paper, version, quiz, at, current)))
        if not entries or len(entries) > 3 or not current():
            raise Hold("NOT_READY")
        self.entries = tuple(entry for _, entry in sorted(entries, key=lambda x: x[0]))
        self.day = at.astimezone(JST).date()
        self.editions = {self.day: self.entries}

    def read(self, key, now):
        return next((e for e in self.entries if e.key == key and e.visible(now)), None)

    def find(self, now, *, query="", lecture=None, since=None, through=None):
        if (since and self.day < since) or (through and self.day > through):
            return []
        matches = []
        for entry in self.entries:
            selection = entry.report.selection
            text = entry.report.article
            if lecture is not None and lecture not in (selection.primary, *selection.related):
                continue
            if fold(query) in fold(text.title + " " + text.summary) and entry.visible(now):
                matches.append(entry)
        return matches
