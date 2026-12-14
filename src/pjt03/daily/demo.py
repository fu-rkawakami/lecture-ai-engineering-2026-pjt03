"""Exercise the same durable queue with authored inputs only. No real user actions."""

from dataclasses import asdict
from datetime import timedelta
from uuid import uuid4

from moto import mock_aws

from pjt03.adapters.dynamo import Store, create_fixture_table, test_client
from pjt03.common.clock import FixtureClock, millis
from pjt03.common.config import LOCAL_ENDPOINT, Settings
from pjt03.daily.desk import Desk
from pjt03.daily.policy import Permit
from pjt03.editorial.claims import selection_data
from pjt03.entrypoints.rehearsal import rehearse


def demo_store(endpoint=None):
    store = Store(test_client(endpoint), Settings("local", "dev", LOCAL_ENDPOINT), test_id=uuid4())
    create_fixture_table(store.client, store.table)
    return store


def build(store):
    nights = rehearse(store)
    clock = FixtureClock(nights[0].collected_at)
    permit = Permit(
        "demo", "authored", millis(nights[-1].delivery_at + timedelta(days=2)), frozenset()
    )
    desk = Desk(store, clock, permit)
    results = []
    for night in nights:
        day = night.delivery_at.date()
        clock.at = night.collected_at
        for report in night.reports:
            if report.status != "READY":
                continue
            record = dict(
                status="DRAFT",
                event_id=report.event.event_id,
                selection=selection_data(report.selection),
                article=asdict(report.article),
                proof=asdict(report.proof),
                question=asdict(report.question) if report.question else None,
            )
            desk.enqueue(day, report.event, record)
        store.commit(dict(pk="NIGHT", sk=day.isoformat(), state="DONE", grant=permit.grant))
        for item in desk.admin():
            if item["state"] == "READY":
                desk.decide(
                    item["id"],
                    item["version"],
                    "approve_both" if item.get("question") else "approve",
                    "模擬承認",
                )
        clock.at = night.delivery_at
        desk = Desk(store, clock, permit)
        issue = desk.publish()
        if issue != desk.publish():
            raise RuntimeError("DUPLICATE_ISSUE")
        results.append(
            dict(
                day=issue["sk"],
                received=night.received,
                events=len(night.reports),
                published=len(issue["ids"]),
                replayed_without_duplicate=True,
            )
        )
    return desk, results


def demo(web=None):
    with mock_aws():
        desk, results = build(demo_store())
        if web:
            web(desk)
        return results
