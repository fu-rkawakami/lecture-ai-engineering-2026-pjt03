"""Operations on the local, authored-source register. No credential or network access."""

from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime

from pjt03.common.clock import millis
from pjt03.common.config import digest, encoded, fixture_url
from pjt03.editorial.events import Event
from pjt03.editorial.selection import Hold


@dataclass(frozen=True)
class Destination:
    provider: str
    project: str
    tier: str
    store: bool
    cache: str
    abuse_review: str


# Policies must explicitly allow the conservative retention profile even in simulations.
OPENAI = Destination("openai", "fixture-o", "paid", False, "explicit-no-write", "standard-30d")
GOOGLE = Destination("google", "fixture-g", "paid", False, "off-possible-12h", "standard")
DESTINATIONS = (OPENAI, GOOGLE)


@dataclass(frozen=True)
class Grant:
    source_hash: str
    policy_id: str
    revision: int
    basis: str
    expires_at: int
    purpose: str
    fields: tuple[str, ...]
    destinations: tuple[Destination, ...]
    web: bool
    slack: bool


@dataclass(frozen=True)
class Permissions:
    lookup: Callable[[str], Grant | None]

    def check(
        self,
        event: Event,
        now: datetime,
        expected: tuple[str, ...] | None = None,
        *,
        channel: str = "edit",
    ) -> tuple[str, ...]:
        if channel not in ("edit", "web", "slack") or not event.stories:
            raise Hold("PERMISSION_DENIED")
        versions = []
        for story in event.stories:
            story.verify(now)
            source = story.source
            try:
                grant = self.lookup(source.source_id)
            except Exception:
                raise Hold("REGISTER_UNAVAILABLE") from None
            if not (
                isinstance(grant, Grant)
                and grant.source_hash == source.fingerprint
                and grant.policy_id == source.policy_id
                and grant.purpose == "dev"
                and type(grant.revision) is int
                and grant.revision > 0
                and type(grant.expires_at) is int
                and millis(now) < grant.expires_at
                and isinstance(grant.basis, str)
                and fixture_url(grant.basis)
                and grant.fields == ("title", "description")
                and grant.destinations == DESTINATIONS
                and grant.web is True
                and (channel == "web" or grant.slack is True)
            ):
                raise Hold("PERMISSION_DENIED")
            versions.append(digest(encoded(asdict(grant))))
        if expected is not None and tuple(versions) != expected:
            raise Hold("PERMISSION_CHANGED")
        return tuple(versions)
