"""Allowlisted OpenAI finish diagnostics for the fictional comparison only."""


def completion(body):
    """Keep separate from decoding, billing and acceptance. Never retain raw error text."""
    if not isinstance(body, dict) or body.get("error") is not None:
        return "UNKNOWN"
    details = body.get("incomplete_details")
    if body.get("status") == "completed" and details is None:
        return "COMPLETED"
    if body.get("status") != "incomplete":
        return "UNKNOWN"
    reason = details.get("reason") if isinstance(details, dict) else None
    if reason == "max_output_tokens":
        return "OUTPUT_LIMIT"
    if reason == "content_filter":
        return "FILTERED"
    return "INCOMPLETE"
