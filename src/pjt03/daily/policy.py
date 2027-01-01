"""A private, version-bound opt-in. Never infer rights from credentials or a feed URL."""

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from pjt03.common.clock import JST, millis
from pjt03.common.config import digest, encoded
from pjt03.daily import early
from pjt03.editorial.paper_pilot import TERMS
from pjt03.editorial.selection import ROOT, Hold, exact


@dataclass(frozen=True)
class Permit:
    purpose: str
    grant: str
    until: int
    excluded: frozenset[str]
    limit: int = 0
    extended: bool = False
    path: Path | None = None
    banned: tuple[str, ...] = ()

    def check(self, now, expected=None):
        if millis(now) >= self.until or expected is not None and expected != self.grant:
            raise Hold("PERMISSION_CHANGED")
        if self.path is None:
            if self.purpose != "demo":
                raise Hold("PERMISSION_DENIED")
        elif read_permit(self.path, self.purpose) != self:
            raise Hold("PERMISSION_CHANGED")


def read_permit(path, purpose):
    try:
        path = Path(path).resolve(strict=True)
        if path.is_relative_to(ROOT) or not path.is_file() or path.stat().st_size > 2_000_000:
            raise ValueError
        return parse_permit(json.loads(path.read_bytes()), purpose, path)
    except OSError, TypeError, ValueError, OverflowError, RecursionError, RuntimeError:
        raise Hold("PERMISSION_DENIED") from None


NEW_ARTICLE_FORMAT = "six"

# End of the original permission and start of mandatory owner continuity checks.
OWNER_STOP = datetime(2027, 1, 1, tzinfo=JST)
OWNER_POLICY = "owner-manual-2026-v1"
OWNER_EXTENSION_STOP = datetime(2027, 1, 11, tzinfo=JST)
OWNER_EXTENSION_POLICY = "owner-manual-session-extension-2027-v1"
# Validation ceiling only. This grants no operating time.
COURSE_DEADLINE = datetime(2027, 3, 1, 12, tzinfo=JST)


def parse_permit(row, purpose, path=None, *, owner_window=False):
    try:
        web = "local_web" if path is not None else "aws_web"
        common = "policy_id purpose source basis expires_at fetch metadata excluded_event_ids"
        banned = row.get("banned", [])
        if "banned" in row:
            if (
                purpose == "candidate"
                or not isinstance(banned, list)
                or not all(isinstance(x, str) and 0 < len(x.strip()) <= 80 for x in banned)
            ):
                raise ValueError
            common += " banned"
        if purpose in ("daily", "rehearsal", "early"):
            exact(row, common + f" retain_abstract openai_paid google_paid {web} limit_micro_usd")
            limit = row["limit_micro_usd"]
            if (
                type(limit) is not int
                or limit <= 0
                or row["google_paid"] is not (not owner_window)
                or not all(row[key] is True for key in ("retain_abstract", "openai_paid", web))
            ):
                raise ValueError
        elif purpose == "candidate":
            exact(row, common + " extended")
            if type(row["extended"]) is not bool:
                raise ValueError
            limit = 0
        else:
            raise ValueError
        if owner_window:
            if (
                purpose != "early"
                or path is not None
                or row["policy_id"] != OWNER_POLICY
                or limit > 3_500_000
                or millis(datetime.fromisoformat(row["expires_at"])) != millis(OWNER_STOP)
            ):
                raise ValueError
        elif purpose == "early" and (
            path is not None
            or row["policy_id"] != early.POLICY_ID
            or limit > 4_000_000
            or millis(datetime.fromisoformat(row["expires_at"])) != millis(early.STOP)
        ):
            raise ValueError
        ids = row["excluded_event_ids"]
        if not (
            row["purpose"] == purpose
            and row["source"] == (early.SOURCE_ID if purpose == "early" else "arxiv_cs_cl")
            and row["basis"] == TERMS
            and row["fetch"] is True
            and row["metadata"] is True
            and type(row["policy_id"]) is str
            and row["policy_id"].strip()
            and type(ids) is list
            and all(re.fullmatch("[a-f0-9]{64}", x) for x in ids)
        ):
            raise ValueError
        return Permit(
            purpose,
            digest(encoded(row)),
            millis(datetime.fromisoformat(row["expires_at"])),
            frozenset(ids),
            limit,
            row.get("extended", False),
            path,
            tuple(banned),
        )
    except OSError, TypeError, ValueError, OverflowError, RecursionError, RuntimeError:
        raise Hold("PERMISSION_DENIED") from None
