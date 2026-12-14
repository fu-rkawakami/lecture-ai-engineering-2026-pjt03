"""Serve only the two packaged examples via a Cognito-protected HTTP API v2 route."""

import os
import time
from pathlib import Path

PAGES = {"index": "index.html", "sources": "sources.html"}
ROOT = Path(__file__).parent
ROUTE = "GET /preview/{page}"


def response(status: int, body: str = "") -> dict:
    return {
        "statusCode": status,
        "headers": {
            "content-type": "text/plain; charset=utf-8",
            "cache-control": "private, no-store",
            "x-content-type-options": "nosniff",
            "referrer-policy": "no-referrer",
        },
        "body": body,
    }


def allowed(event: dict) -> bool:
    # The signer and token audience are checked by API Gateway. Never parse caller headers.
    context = event["requestContext"]
    jwt = context["authorizer"]["jwt"]
    claims = jwt["claims"]
    owner = os.environ["OWNER_SUB"]
    return (
        event["version"] == "2.0"
        and event["routeKey"] == ROUTE
        and context["http"]["method"] == "GET"
        and context["apiId"] == os.environ["API_ID"]
        and claims["iss"] == os.environ["ISSUER"]
        and claims["client_id"] == os.environ["CLIENT_ID"]
        and claims["token_use"] == "access"
        and type(jwt["scopes"]) is list
        and "openid" in jwt["scopes"]
        and int(claims["exp"]) > time.time()
        and bool(owner)
        and owner != "disabled"
        and claims["sub"] == owner
    )


def handler(event, _context):
    try:
        if not allowed(event):
            return response(403)
        filename = PAGES.get(event["pathParameters"]["page"])
        if not filename:
            return response(404)
    except KeyError, TypeError, ValueError, OverflowError:
        return response(403)
    try:
        return response(200, (ROOT / filename).read_text(encoding="utf-8"))
    except Exception:
        # Deliberately keep source data, user identifiers and tokens out of the logs.
        return response(500)
