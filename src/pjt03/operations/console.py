"""Authenticated operator actions. Never fetch a URL supplied in an HTTP request."""

import os
import re
from datetime import datetime
from uuid import UUID, uuid4

from pjt03.administration.policy import public_url
from pjt03.common.clock import JST, closed, utc
from pjt03.common.rehearsal import rehearsal
from pjt03.daily import quality
from pjt03.daily.desk import Desk
from pjt03.daily.export import operations_input
from pjt03.daily.recovery import resolve
from pjt03.daily.revision import edit
from pjt03.editorial.selection import Hold, exact
from pjt03.evaluation import WEB_DAYS
from pjt03.operations import inspection, interests, trial
from pjt03.operations.budget_status import daily_budget_status, provider_ceilings
from pjt03.operations.insights import attach_visibility, insights, overtaken
from pjt03.operations.owner_window import window
from pjt03.operations.runtime import active, install, live, toggle
from pjt03.reader.contract import ApiError
from pjt03.run_control.allocations import (
    breakdown,
    effective_limit,
    has_legacy_daily_probe_day,
)


def save_source(store, body):
    exact(body, "id revision name url enabled")
    key, rev = body["id"], body["revision"]
    url = public_url(body["url"])
    name = body["name"]
    if (
        not isinstance(name, str)
        or not name.strip()
        or not name.isprintable()
        or len(name) > 60
        or type(rev) is not int
        or type(body["enabled"]) is not bool
        or "?" in url
    ):
        raise ValueError
    if key == "" and rev == 0:
        key = uuid4().hex
    elif not re.fullmatch("[a-f0-9]{32}", key) or store.get("SOURCES", key).get("revision") != rev:
        raise Hold("REVISION_MISMATCH")
    store.commit(
        dict(
            pk="SOURCES", sk=key, name=name.strip(), url=url, enabled=body["enabled"], revision=rev
        )
    )


def _article_defaults(items):
    return [{"discovery_source_ids": None, "evidence_sources": None, **item} for item in items]


def settings_snapshot(binding, at):
    real_now = utc(at).astimezone(JST)
    # Evaluate strictly at the single real_now instant passed in (match server_now),
    # without triggering a second clock read via rehearsal.review_date().
    token = rehearsal.set(None)
    try:
        limit = effective_limit(binding["limit"], day=real_now.date().isoformat())
    finally:
        rehearsal.reset(token)
    return dict(
        limit_micro_usd=limit,
        enabled="paused" not in binding and "revoked" not in binding,
    )


def dashboard(store, clock, *, shared_start=None, server_clock=None, again=False):
    now = utc(clock.now()).astimezone(JST)
    real_now = now if server_clock is None else utc(server_clock.now()).astimezone(JST)
    binding = store.get("SETUP", "READY")
    stats = list(store.query("STATS", ""))
    last = store.get("MONITOR", now.date().isoformat())
    cost_day = _cost_day(store, clock).isoformat() if window(store) else real_now.date().isoformat()
    total = store.get("PROBE_DAY#" + cost_day, "TOTAL")
    metrics = dict(
        answers=sum(s.get("answers", 0) for s in stats),
        views=sum(s.get("views", 0) for s in stats),
        published=0,
        last_monitor=last.get("state", "本日未確認"),
        monitor_day=now.date().isoformat(),
        spent_micro_usd=total.get("spent_micro_usd", 0),
        budget_status=None,
    )
    result = dict(
        server_now=real_now.isoformat(),
        articles=[],
        reviews=[],
        metrics=metrics,
        control=None,
        sources=[
            dict(
                id=r["sk"],
                name=r["name"],
                url=r["url"],
                enabled=r["enabled"],
                revision=r["revision"],
            )
            for r in store.query("SOURCES", "")
        ],
    )
    early = store.settings.purpose == "early"
    if binding.get("discovery_plan"):
        result["discovery_enabled"] = True
    if store.settings.purpose == "daily":
        # Only normal reader detail requests enter STATS. No trial subject joins.
        observed = {}
        for stat in stats:
            if "views" in stat or stat.get("lists"):
                day = stat["sk"].split("#", 1)[0]
                observed[day] = observed.get(day, 0) + stat.get("views", 0)
        metrics["web_days"] = {
            day: observed.get(day) for day in WEB_DAYS if day < now.date().isoformat()
        }
    if early:
        result["early"] = True
        if not binding:
            if shared_start is not None:
                raise ApiError(409, "UNAVAILABLE")
            return result
    if not binding:
        if shared_start is not None:
            raise ApiError(409, "UNAVAILABLE")
        from pjt03.operations.preview import available

        if items := available(store, clock):
            result.update(preview=True, articles=_article_defaults(items))
        return result
    enabled = (
        "paused" not in binding and "revoked" not in binding and not closed(now, binding["until"])
    )
    if shared_start is None:
        result["control"] = dict(
            enabled=enabled,
            revision=binding["revision"],
            source="arXiv cs.IR" if early else "arXiv cs.CL",
            until=datetime.fromtimestamp(binding["until"] / 1000, JST).isoformat(),
            limit_micro_usd=effective_limit(binding["limit"], day=cost_day),
            live=live(),
        )
        metrics["budget_status"] = daily_budget_status(
            binding["limit"],
            total,
            day=cost_day,
            legacy_conflict=has_legacy_daily_probe_day(store, cost_day),
        )
    else:
        result["settings_snapshot"] = settings_snapshot(binding, real_now)
    if enabled:
        desk = Desk(store, clock, active(store, now))
        # One reading, so that the list and its counts agree. Before the pin there were two.
        found = desk.found() if desk.target else None
        saved = found and found[0]
        admin_rows = desk.admin(found)
        articles = admin_rows + quality.samples(desk)
        result["insights"] = insights(
            store,
            now,
            desk.permit.grant,
            first_day=shared_start,
            admin_rows=admin_rows,
            saved=saved,
        )
        issued = result["insights"].pop("issued", None)
        desk.check(desk.now())
        result["inspection"], reviews = inspection.dashboard(desk)
        if result.get("discovery_enabled"):
            from pjt03.operations.discovery import held_reviews

            result["product_holds"] = held_reviews(store, clock)
            if early:
                from pjt03.operations import correction, release_edit

                correction.attach_reviews(desk, admin_rows)
                articles.extend(release_edit.samples(desk))
            desk.check(desk.now())
        result.update(
            articles=_article_defaults(articles), reviews=reviews[:100], review_count=len(reviews)
        )
        reader = desk
        if early and shared_start is None:
            from pjt03.operations.products import PublishedDesk

            reader = PublishedDesk(store, clock, desk.permit, os.environ["OWNER_SUB"])
        listing, _ = reader.listing()
        if saved is not None and not again and overtaken(saved, issued, listing):
            # Published while this answer was made. Read all of it once more, never in a loop.
            return dashboard(
                store, clock, shared_start=shared_start, server_clock=server_clock, again=True
            )
        attach_visibility(result["insights"], listing)
        metrics["published"] = len(listing)
        if not early or shared_start is not None:
            result["interests"] = interests.summary(desk, listing, stats, real_now)
    return result


def _cost_day(store, clock):
    if window(store):
        clock = store.run.clock
    return clock.now().astimezone(JST).date()


def api_costs(store, clock):
    """Read the current scope only, on demand. All values are integer micro-USD."""
    binding = store.get("SETUP", "READY")
    if not binding:
        raise ApiError(403, "FORBIDDEN")
    today = _cost_day(store, clock)
    cost_day = today.isoformat()
    limit = effective_limit(binding["limit"], day=cost_day)

    def line(ceiling):
        return dict(today=0, reserved=0, month=0, month_reserved=0, ceiling=ceiling)

    current = {}
    total = line(limit)
    providers = {name: line(cap) for name, cap in provider_ceilings(limit, day=cost_day).items()}
    legacy_conflict = False
    for n in range(1, today.day + 1):
        day = today.replace(day=n)
        day_str = day.isoformat()
        if has_legacy_daily_probe_day(store, day_str):
            legacy_conflict = True
        row = store.get("PROBE_DAY#" + day_str, "TOTAL")
        if not row:
            continue
        if day == today:
            current = row
            for name, cap in provider_ceilings(limit, row, day=cost_day).items():
                providers[name]["ceiling"] = cap
        for name, amounts in [("total", total), *providers.items()]:
            if name == "total":
                spent, held = row["spent_micro_usd"], row["reserved_micro_usd"]
            else:
                account = row.get("providers", {}).get(name, {})
                spent, held = account.get("spent", 0), account.get("reserved", 0)
            amounts["month"] += spent
            amounts["month_reserved"] += held
            if day == today:
                amounts.update(today=spent, reserved=held)
    # Older rows may lack attribution. Preserve their full cost without guessing.
    incomplete = legacy_conflict or any(
        total[k] != sum(p[k] for p in providers.values())
        for k in ("today", "reserved", "month", "month_reserved")
    )
    return dict(
        day=today.isoformat(),
        providers=providers,
        total=total,
        incomplete=incomplete,
        allocation=None if incomplete else breakdown(current, limit, day=cost_day),
    )


def route(store, clock, path, method, data):
    if (
        store.settings.purpose == "early"
        and path
        not in (
            "desk",
            "costs",
            "decision",
            "inspection",
            "edit",
            "resolve",
            "control",
        )
        and not (
            path
            in (
                "discovery",
                "discovery/primary",
                "discovery/rules",
                "release/revoke",
                "release/proposals",
                "release/revisions",
            )
            and store.get("SETUP", "READY").get("discovery_plan")
        )
    ):
        raise ApiError(403, "FORBIDDEN")
    if method == "GET":
        if path == "discovery":
            from pjt03.operations.discovery import dashboard as discovery_board

            return discovery_board(store, clock)
        if path == "costs":
            return api_costs(store, clock)
        if path == "desk":
            return dashboard(store, clock)
        if path == "results":
            return trial.results(store, clock)
        if path == "report":
            return operations_input(store, active(store, clock.now()), clock.now())
    if method != "POST":
        raise ApiError(404, "UNAVAILABLE")
    now = clock.now()
    if path in ("release/proposals", "release/revisions"):
        from pjt03.operations import correction

        return correction.request(store, clock, path, data)
    if path == "discovery/primary":
        from pjt03.operations.discovery import register

        register(store, clock, data)
    elif path == "discovery/rules":
        from pjt03.operations.feed_rules import manage

        manage(store, clock, data)
    elif path == "release/revoke":
        from pjt03.operations.releases import revoke

        exact(data, "id version")
        if type(data["version"]) is not int or not re.fullmatch("[a-f0-9]{64}", data["id"]):
            raise ValueError
        revoke(Desk(store, clock, active(store, now)), data["id"], data["version"])
    elif path == "setup":
        install(store, now, data)
    elif path == "control":
        toggle(store, now, data)
    elif path == "source":
        save_source(store, data)
    elif path == "trial":
        cfg = exact(data, "config")["config"]
        if os.environ["OWNER_SUB"] in cfg["subjects"] or any(
            type(subject) is not str or str(UUID(subject)) != subject for subject in cfg["subjects"]
        ):
            raise ValueError
        trial.install(store, clock, cfg)
    elif path == "withdraw":
        subject = exact(data, "subject")["subject"]
        if type(subject) is not str or str(UUID(subject)) != subject:
            raise ValueError
        trial.withdraw(store, clock, subject)
    elif path == "trial/close":
        trial.close(store, clock, exact(data, "version")["version"])
    elif path == "resolve":
        resolve(store, now, exact(data, "receipt")["receipt"])
    elif path == "inspection":
        inspection.record(Desk(store, clock, active(store, now)), data)
    elif path in ("decision", "edit"):
        desk = Desk(store, clock, active(store, now))
        if type(data.get("version")) is not int or not re.fullmatch("[a-f0-9]{64}", data["id"]):
            raise ValueError
        review = data.get("review")
        data = {k: v for k, v in data.items() if k != "review"}
        if path == "decision":
            keys = "id version action reason confirmed"
            if "confirmed_article_format" in data:
                if data.get("action") not in ("approve", "approve_both") or data[
                    "confirmed_article_format"
                ] not in ("six", "legacy"):
                    raise Hold("REVISION_MISMATCH")
                keys += " confirmed_article_format"
            if "warning_reviews" in data:
                if type(data["warning_reviews"]) is not list:
                    raise ValueError
                keys += " warning_reviews"
            if "reapproval_confirmation" in data:
                value = data["reapproval_confirmation"]
                if type(value) is not str or not re.fullmatch("[a-f0-9]{64}", value):
                    raise ValueError
                if data.get("action") not in ("approve", "approve_both"):
                    raise Hold("REVIEW_REQUIRED")
                keys += " reapproval_confirmation"
            exact(data, keys)
            if type(data["confirmed"]) is not bool:
                raise ValueError
            if data["action"] == "assess":
                quality.assess(desk, data["id"], data["version"], data["reason"], review)
            else:
                desk.decide(**data, review=review)
        else:
            exact(data, "id version kind changes reason")
            if data["kind"] == "release_hold":
                from pjt03.operations import release_edit

                release_edit.request(desk, data, review)
                return {"ok": True}
            edit(
                desk,
                data["id"],
                data["version"],
                data["kind"],
                data["changes"],
                data["reason"],
                review=review,
            )
    else:
        raise ApiError(404, "UNAVAILABLE")
    return {"ok": True}
