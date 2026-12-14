"""F01: a single invocation does at most one GET per approved source."""

from collections.abc import Callable
from datetime import datetime, timedelta
from platform import python_version

from pjt03.adapters.dynamo import Conflict, Store
from pjt03.adapters.feed_http import FixtureTransport, HttpsFeed, Transport, request_headers
from pjt03.collection.feed import MAX_ITEM_BYTES, InvalidFeed, parse_feed
from pjt03.collection.materials import MaterialRef, MaterialWriter
from pjt03.collection.persistence import publish_progress, recover, stage, unchanged
from pjt03.collection.snapshot import eastern_day
from pjt03.common.clock import (
    CANDIDATE_END,
    CANDIDATE_START,
    JST,
    OBSERVE_AFTER,
    OBSERVE_START,
    Clock,
    millis,
    observation_schedule,
    schedule,
    slot_id,
    utc,
)
from pjt03.common.config import ConfigError, Settings, Source, encoded, fixture_url
from pjt03.common.result import Result
from pjt03.run_control.job import Job, LeaseLost
from pjt03.run_control.policy import (
    TERMINAL,
    TIMEOUT_MARGIN,
    WAIT_REVIEW_MS,
    WORK_SECONDS,
    Failure,
    can_retry,
    http_failure,
    retry_after_ms,
)


class Collector:
    def __init__(
        self,
        store: Store,
        clock: Clock,
        transport: Transport,
        *,
        code_rev: str,
        config_hash: str,
        activated_at: datetime,
        dependency_hash: str,
        remaining_s: Callable[[], float] | None = None,
        material_writer: MaterialWriter | None = None,
    ):
        self.store = store
        self.clock = clock
        self.transport = transport
        self.code_rev = code_rev
        self.config_hash = config_hash
        self.dependency_hash = dependency_hash
        self.activated_at = utc(activated_at)
        self.remaining_s = remaining_s
        self.material_writer = material_writer
        if store.settings.fetch_enabled:
            if not isinstance(transport, HttpsFeed):
                raise ConfigError()
        elif not isinstance(transport, FixtureTransport) or store.settings.env != "local":
            raise ConfigError("PURPOSE_DENIED")
        if material_writer is not None:
            if store.settings.purpose != "observe":
                raise ConfigError("PURPOSE_DENIED")
            writer_settings = getattr(material_writer, "settings", None)
            if isinstance(writer_settings, Settings) and writer_settings != store.settings:
                raise ConfigError("PURPOSE_DENIED")

    def collect(
        self, source: Source, scheduled_at: datetime, *, invocation_start: float | None = None
    ) -> Result:
        # A single scheduled invocation shares its work budget across all feeds.
        start = self.clock.monotonic() if invocation_start is None else invocation_start
        now = self.clock.now()
        at = utc(scheduled_at)
        settings = self.store.settings
        observe = settings.purpose == "observe"
        timetable = observation_schedule if observe else schedule
        slot, following = timetable(at, source.hours_jst)
        key = slot_id(slot)
        if not source.permitted(millis(now), now.astimezone(JST).date()):
            return Result(source.source_id, key, "SKIPPED", "SOURCE_DISABLED")
        if (
            settings.fetch_enabled
            and self.transport.approved.get(source.policy_id) != source.fingerprint
        ):
            return Result(source.source_id, key, "SKIPPED", "SOURCE_DISABLED")
        begin = OBSERVE_AFTER if observe else CANDIDATE_START
        end = CANDIDATE_START if observe else CANDIDATE_END + timedelta(days=1)
        if settings.purpose == "dev":
            if not fixture_url(source.feed_url):
                return Result(source.source_id, key, "SKIPPED", "PURPOSE_DENIED")
            begin = self.activated_at - timedelta(days=7)
            end = OBSERVE_AFTER + timedelta(milliseconds=1)
        if (
            slot < self.activated_at
            or slot < begin
            or slot >= end
            or (observe and (slot < OBSERVE_START or at >= end))
        ):
            return Result(source.source_id, key, "SKIPPED", "NO_DUE_SLOT")
        if at > now:
            return Result(source.source_id, key, "SKIPPED", "TOO_EARLY")

        def out_of_time(reserve: float = 0.0) -> bool:
            if self.clock.monotonic() - start + reserve >= WORK_SECONDS:
                return True
            return self.remaining_s is not None and self.remaining_s() <= TIMEOUT_MARGIN + reserve

        initial = dict(
            slot_at=millis(slot),
            end_at=millis(min(following, end)),
            next_slot_at=millis(following),
            config_hash=self.config_hash,
            code_rev=self.code_rev,
            source_hash=source.fingerprint,
            dependency_hash=self.dependency_hash,
            python=python_version(),
        )
        try:
            # At most one earlier active slot needs closing. No old GET is replayed.
            for _ in range(2):
                job = Job.acquire(self.store, self.clock, source.source_id, key, initial)
                if isinstance(job, Result):
                    return job
                result = self._process(source, job, millis(begin), out_of_time)
                if job.slot == key or result.status not in TERMINAL or out_of_time():
                    return result
            raise Conflict()
        except Conflict:
            return Result(source.source_id, key, "SKIPPED", "STORE_CONFLICT")
        except LeaseLost:
            return Result(source.source_id, key, "SKIPPED", "LEASE_LOST")

    def _process(
        self, source: Source, job: Job, begin: int, out_of_time: Callable[..., bool]
    ) -> Result:
        if job.run["status"] in ("CALLING", "STAGED"):
            rows = recover(job)
            if isinstance(rows, Result):
                return rows
            return publish_progress(job, rows, out_of_time)
        if job.now() >= job.run["end_at"]:
            return job.finish("MISSED", "WINDOW_CLOSED")
        if out_of_time(25):
            return job.pause("TIME_SLICE")
        attempt = job.reserve(source.min_interval_s * 1000)
        if isinstance(attempt, Result):
            return attempt
        headers = request_headers(job.state)
        before = job.assert_owner()
        if source.feed_kind == "daily" and (
            "last_channel_at" not in job.state
            or eastern_day(job.state["last_channel_at"]) != eastern_day(before)
        ):
            # Validators for yesterday's issue cannot confirm today's coverage.
            headers = {}
        if before >= job.run["end_at"] or not source.permitted(
            before, self.clock.now().astimezone(JST).date()
        ):
            return job.fail(attempt, Failure("WINDOW_CLOSED"))
        if out_of_time(25):
            # The reservation is durable, but the request has not left the process.
            return job.fail(attempt, Failure("TIME_SLICE", temporary=True, cause="internal"))
        interval = source.min_interval_s * 1000
        if job.attempt > 1 and not can_retry(
            before, interval, job.run["next_slot_at"], job.run["end_at"]
        ):
            return job.fail(attempt, Failure("WINDOW_CLOSED"))
        # Account for transaction latency when computing the next allowed request.
        attempt["sent_after"] = before
        job.state["next_allowed_at"] = max(job.state["next_allowed_at"], before + interval)
        response = self.transport.get(source, headers)
        received = job.assert_owner()
        if isinstance(response, Failure):
            return job.fail(attempt, response)
        attempt.update(
            http_status=response.status, received_at=received, bytes=len(response.payload)
        )
        failure = http_failure(response.status)
        try:
            deadline = retry_after_ms(response.header("retry-after"), received)
        except ValueError:
            deadline = 0
            attempt["warning"] = "INVALID_RETRY_AFTER"
            if response.status != 200 and not (failure and failure.block):
                failure = Failure("FETCH_CONFIG_ERROR", block=True)
        if deadline - received > WAIT_REVIEW_MS:
            # Honor the full deadline. Never convert an excessive wait to a shorter retry.
            attempt["warning"] = "RETRY_AFTER_REVIEW"
            if failure is None:
                job.run["block_after_finish"] = "RETRY_AFTER_REVIEW"
            elif not failure.block:
                failure = Failure("RETRY_AFTER_REVIEW", block=True)
        if failure:
            return job.fail(attempt, failure, deadline)
        job.state["next_allowed_at"] = max(job.state["next_allowed_at"], deadline)
        if response.status == 304:
            if not headers:
                return job.fail(attempt, Failure("INVALID_FEED"))
            return unchanged(job, attempt)
        material_saved: int | None = None
        material_unavailable: int | None = None
        on_description = None
        material_tallies = [0, 0]
        if self.material_writer is not None:
            if self.store.settings.purpose != "observe":
                raise ConfigError("PURPOSE_DENIED")
            writer = self.material_writer
            settings = self.store.settings

            def on_description(item, raw_description, channel_at):
                captured_at = job.assert_owner()
                # Never let optional writes exhaust the budget for staging the metadata.
                if out_of_time(10.0):
                    material_tallies[1] += 1
                    return None
                try:
                    ref = writer.write_description(
                        settings=settings,
                        source=source,
                        item=item,
                        raw_description=raw_description,
                        channel_at=channel_at,
                        captured_at=captured_at,
                    )
                except LeaseLost, ConfigError:
                    raise
                except Exception:
                    material_tallies[1] += 1
                    return None
                if not isinstance(ref, MaterialRef):
                    material_tallies[1] += 1
                    return None
                ref_dict = ref.as_dict()
                if len(encoded({**dict(item), "material": ref_dict})) > MAX_ITEM_BYTES:
                    material_tallies[1] += 1
                    return None
                material_tallies[0] += 1
                return ref_dict

        try:
            batch = parse_feed(
                response.payload,
                source,
                self.store.settings.purpose,
                self.clock.now(),
                on_description=on_description,
            )
        except InvalidFeed:
            return job.fail(attempt, Failure("INVALID_FEED"))
        if self.material_writer is not None:
            material_saved, material_unavailable = material_tallies
        rows = stage(
            job,
            attempt,
            batch,
            response,
            begin,
            material_saved=material_saved,
            material_unavailable=material_unavailable,
        )
        return publish_progress(job, rows, out_of_time)
