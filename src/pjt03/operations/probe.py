"""Check the private published projection via a SigV4-only API Gateway route."""

import json
import os
import re
from http.client import HTTPSConnection
from urllib.parse import urlencode

import boto3
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest

from pjt03.operations.morning import Interrupted, MorningRun
from pjt03.reader.daily import DailyShelf
from pjt03.reader.service import Reader, Role


def get(*, day=None, entry=None):
    api = os.environ["API_ID"]
    if not re.fullmatch("[a-z0-9]{8,16}", api):
        raise ValueError
    host = f"{api}.execute-api.us-east-1.amazonaws.com"
    path = "/api/probe/news"
    if day:
        path += "?" + urlencode(dict(since=day, through=day))
    elif entry:
        if not re.fullmatch("[a-f0-9]{64}", entry):
            raise ValueError
        path += "/" + entry
    credentials = boto3.Session().get_credentials().get_frozen_credentials()
    req = AWSRequest(method="GET", url="https://" + host + path)
    SigV4Auth(credentials, "execute-api", "us-east-1").add_auth(req)
    conn = HTTPSConnection(host, timeout=4)
    try:
        conn.request("GET", path, headers=dict(req.headers))
        with conn.getresponse() as response:
            if response.status != 200 or response.headers.get_content_type() != "application/json":
                raise ValueError
            data = response.read(2_000_001)
            if len(data) > 2_000_000:
                raise ValueError
            return json.loads(data)
    finally:
        conn.close()


def verify_remote(desk, issue):
    from pjt03.common.rehearsal import rehearsal

    def read(**kwargs):
        if io := rehearsal.get():
            return io.probe(**kwargs)
        if isinstance(desk.store, MorningRun):
            desk.store.before_probe()
        return get(**kwargs)

    day = issue["sk"]
    api = Reader(DailyShelf(desk), desk.clock, lambda: Role.MONITOR)
    try:
        if read() != api.news():
            return "INDEX_MISMATCH"
        page = read(day=day)
        if (
            page != api.news(since=day, through=day)
            or [item["entry_id"] for item in page["items"]] != issue["ids"]
        ):
            return "SEARCH_MISMATCH"
        updates = issue.get("question_updates", [])
        for key in [*issue["ids"], *updates]:
            expected = api.detail(key)
            if key in updates and "question" not in expected:
                return "DETAIL_MISMATCH"
            if read(entry=key) != expected:
                return "DETAIL_MISMATCH"
        if [desk.store.get("NEWS", k).get("seal") for k in issue["ids"]] != issue[
            "seals"
        ] or api.news(since=day, through=day) != page:
            return "ISSUE_CHANGED"
    except Interrupted:
        raise
    except Exception:
        return "WEB_UNREACHABLE"
    return ""
