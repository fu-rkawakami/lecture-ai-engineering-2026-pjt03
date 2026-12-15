"""D02. Compare the two indices in one coordinate system, independently of a view."""

from collections.abc import Sequence
from dataclasses import dataclass

from pjt03.editorial.selection import Hold, index


@dataclass(frozen=True)
class Grade:
    choice: bool
    reason: bool
    answer: tuple[int, int]
    explanation: str
    conditions: tuple[str, ...]

    @property
    def correct(self) -> bool:
        return self.choice and self.reason


def score(
    choice: int,
    reason: int,
    *,
    answer: Sequence[int],
    rationale: str,
    conditions: Sequence[str],
) -> Grade:
    """Both inputs and the key must refer to the same approved order."""
    if len(answer) != 2 or len(conditions) != 3:
        raise Hold("INVALID_OPTIONS")
    a, b = index(answer[0], 3), index(answer[1], 3)
    return Grade(index(choice, 3) == a, index(reason, 3) == b, (a, b), rationale, tuple(conditions))


@dataclass(frozen=True)
class Feedback:
    """Transient input and verdict for the loopback page. Never persist the selections."""

    choice: int
    reason: int
    grade: Grade


def feedback(question: dict, choice: int, reason: int) -> Feedback:
    if len(question["choices"]) != 3 or len(question["reasons"]) != 3:
        raise Hold("INVALID_OPTIONS")
    result = score(
        choice,
        reason,
        answer=question["answer"],
        rationale=question["rationale"],
        conditions=question["conditions"],
    )
    return Feedback(choice, reason, result)
