"""Expose counts, stable identifiers and reason codes, never RSS data or errors."""

from dataclasses import asdict, dataclass, field

from pjt03.collection.feed import zero_counts

RUN_STATUSES = frozenset(
    {
        "DONE",
        "INCOMPLETE",
        "SKIPPED",
        "FAILED",
        "MISSED",
        "BLOCKED",
        "READY",
        "WAITING",
        "CALLING",
        "STAGED",
    }
)
RUN_REASONS = frozenset(
    {
        "OK",
        "ALREADY_DONE",
        "NOT_MODIFIED",
        "GAP_SUSPECTED",
        "NO_DUE_SLOT",
        "SOURCE_DISABLED",
        "TOO_EARLY",
        "INVALID_EVENT",
        "CONFIG_INVALID",
        "PURPOSE_DENIED",
        "STORE_CONFLICT",
        "LEASE_LOST",
        "LEASE_BUSY",
        "REVISION_MISMATCH",
        "WINDOW_CLOSED",
        "TIME_SLICE",
        "RETRY_LIMIT",
        "FETCH_REFUSED",
        "TEMPORARY_FAILURE",
        "FETCH_CONFIG_ERROR",
        "OUTCOME_UNKNOWN",
        "RETRY_AFTER_REVIEW",
        "INVALID_FEED",
        "OPERATOR_CLOSED",
        "NON_PUBLIC",
        "UNEXPECTED",
    }
)
COUNT_KEYS = ("received", "outside", "held", "duplicate", "created", "updated", "known")


def known_value(value: object, allowed: frozenset[str], fallback: str) -> str:
    return value if isinstance(value, str) and value in allowed else fallback


def safe_counts(raw: object) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    return {
        key: raw[key]
        for key in COUNT_KEYS
        if key in raw and type(raw[key]) is int and raw[key] >= 0
    }


def diagnostic(exc: Exception, module: str, function: str) -> dict[str, str | int]:
    # Only the last application frame, without paths, exception arguments or local data.
    location = {"module": module, "function": function, "line": 0}
    tb = exc.__traceback__
    while tb is not None:
        frame_module = tb.tb_frame.f_globals.get("__name__", "")
        name = tb.tb_frame.f_code.co_name
        if (
            frame_module.startswith("pjt03.")
            and all(part.isidentifier() for part in frame_module.split("."))
            and name.isidentifier()
        ):
            location = dict(module=frame_module, function=name, line=tb.tb_lineno)
        tb = tb.tb_next
    cls = type(exc)
    kind = (
        cls.__name__
        if cls.__module__.split(".")[0] in {"builtins", "pjt03", "botocore", "ssl", "socket"}
        and cls.__name__.isidentifier()
        else "Exception"
    )
    return dict(reason="UNEXPECTED", error_type=kind, **location)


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
