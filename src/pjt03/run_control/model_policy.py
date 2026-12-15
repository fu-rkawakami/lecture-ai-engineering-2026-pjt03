"""Fail-closed failure classification for paid synthetic model probes."""

from dataclasses import dataclass
from datetime import datetime

from pjt03.common.clock import millis
from pjt03.run_control.policy import next_tick, retry_after_ms

_PROVIDERS = frozenset({"openai", "google", "bedrock"})
_BILLING_CODES = frozenset(
    {
        "api_key_spend_limit_exceeded",
        "billing_blocked",
        "billing_disabled",
        "billing_hard_limit_reached",
        "billing_not_active",
        "insufficient_quota",
        "payment_required",
        "quota_exceeded",
        "servicequotaexceededexception",
        "spend_limit_exceeded",
        "subscriptionrequiredexception",
    }
)
_AUTH_CODES = frozenset(
    {
        "accessdenied",
        "accessdeniedexception",
        "account_deactivated",
        "api_key_expired",
        "api_key_invalid",
        "api_key_not_found",
        "api_key_revoked",
        "auth_blocked",
        "auth_invalid",
        "authentication_error",
        "expiredtoken",
        "expiredtokenexception",
        "incorrect_api_key",
        "invalid_api_key",
        "invalid_organization",
        "invalidclienttokenid",
        "invalidsignatureexception",
        "permission_denied",
        "signaturedoesnotmatch",
        "unauthenticated",
        "unauthorized",
        "unauthorizedexception",
        "unrecognizedclientexception",
    }
)
_TEMP_429 = {
    "openai": frozenset({"rate_limit_exceeded"}),
    "google": frozenset({"rate_limit_exceeded"}),
    "bedrock": frozenset({"throttlingexception", "toomanyrequestsexception"}),
}

REQUEST_CODES = frozenset(
    {
        "invalid_request_error",
        "unsupported_parameter",
        "invalid_value",
        "unsupported_value",
        "invalid_json_schema",
        "model_not_found",
        "context_length_exceeded",
        "missing_required_parameter",
        "invalid_argument",
    }
)
REQUEST_FIELDS = frozenset(
    {
        "input",
        "messages",
        "instructions",
        "model",
        "text",
        "text.format",
        "text.format.schema",
        "reasoning.effort",
        "max_output_tokens",
        "store",
        "prompt_cache_options",
        "response_format",
        "generation_config",
        "system_instruction",
    }
)


def request_issue(code, param):
    """Reduce HTTP 400 to fixed identifiers before any ledger, report or log boundary."""
    return {
        "category": code if isinstance(code, str) and code in REQUEST_CODES else "UNCLASSIFIED",
        "parameter": param if isinstance(param, str) and param in REQUEST_FIELDS else "UNKNOWN",
    }


@dataclass(frozen=True)
class Decision:
    outcome: str
    reason: str
    retry_at: int = 0
    stop: bool = False


def classify_failure(
    provider: str, status: int, code: str, retry_after: str, now: datetime
) -> Decision:
    """Classify a model call failure without retrying in-process or leaking raw messages."""
    now_ms = millis(now)
    if (
        type(provider) is not str
        or type(status) is not int
        or not 100 <= status <= 599
        or (code is not None and type(code) is not str)
        or (retry_after is not None and type(retry_after) is not str)
    ):
        return Decision("UNKNOWN", "OUTCOME_UNKNOWN")
    prov = provider.strip().lower()
    if prov not in _PROVIDERS:
        return Decision("UNKNOWN", "OUTCOME_UNKNOWN")
    norm_code = (code or "").strip().lower()
    if status == 402 or (status in (400, 401, 403, 429) and norm_code in _BILLING_CODES):
        return Decision("STOPPED", "BILLING_BLOCKED", stop=True)
    if status in (401, 403) or (status == 400 and norm_code in _AUTH_CODES):
        return Decision("STOPPED", "AUTH_BLOCKED", stop=True)
    if status == 429 and norm_code in _TEMP_429[prov]:
        header = (retry_after or "").strip() or None
        try:
            allowed_ms = retry_after_ms(header, now_ms)
        except ValueError:
            return Decision("UNKNOWN", "OUTCOME_UNKNOWN")
        return Decision("TEMPORARY_FAILURE", "TEMPORARY_FAILURE", next_tick(now_ms, allowed_ms))
    return Decision("UNKNOWN", "OUTCOME_UNKNOWN")
