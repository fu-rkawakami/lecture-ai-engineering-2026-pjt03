"""Expose counts, stable identifiers and reason codes, never RSS data or errors."""

from dataclasses import asdict, dataclass, field

from pjt03.collection.feed import zero_counts


@dataclass(frozen=True)
class Result:
    source_id: str
    slot_id: str
    status: str
    reason: str
    counts: dict[str, int] = field(default_factory=zero_counts)
    attempt_no: int = 0
    resume_count: int = 0

    def public(self) -> dict:
        return asdict(self)
