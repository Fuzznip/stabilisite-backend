"""Wise Old Man group gains. Never fetch WOM from a staff page request."""

import math
import time
from datetime import datetime, timezone

from sqlalchemy.dialects.postgresql import insert

from app import db
from helper.wise_old_man import WomError, fetch_activity_group
from models.clan_activity import ClanActivityMonth, ClanActivityMonthEvidence
from services.clan_engagement import midnight, shift_month


def timestamp(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("Missing WOM timezone")
    return stamp.astimezone(timezone.utc)


def comparable_gains(rows, joined, start, end):
    """Validate each source pair and yield positive deltas and measured zeroes."""
    seen = set()
    try:
        if not isinstance(rows, list):
            raise ValueError("Expected group gains")
        for row in rows:
            player = row["player"]["id"]
            if type(player) is not int or player in seen:
                raise ValueError("Invalid or duplicate WOM player")
            seen.add(player)
            if player not in joined or not row["startDate"] or not row["endDate"]:
                continue
            before, after = timestamp(row["startDate"]), timestamp(row["endDate"])
            if not max(start, joined[player]) <= before < after < end:
                continue
            ranked = [m for m in row["data"] if m["start"] >= 0 and m["end"] >= 0]
            if not ranked:
                continue
            metrics = {}
            for metric in ranked:
                key, gain = metric["metric"], metric["gained"]
                if key in metrics or not math.isfinite(gain):
                    raise ValueError("Invalid WOM gain")
                metrics[key] = max(0, gain)
            yield player, metrics
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        raise WomError("Invalid WOM group gains") from error


def summarize_month(rows, joined, links, start, end):
    """Count progress once per known owner, but include all comparable account gains."""
    totals = {"ehp": 0.0, "ehb": 0.0}
    measured = set()
    active = set()
    comparable = linked = 0
    for player, metrics in comparable_gains(rows, joined, start, end):
        comparable += 1
        owner = links.get(str(player))
        if owner:
            linked += 1
        for key, gain in metrics.items():
            if key in totals:
                measured.add(key)
                totals[key] += gain
            elif gain > 0 and owner:
                active.add(owner["member_id"])
    return {
        "month": start.date().replace(day=1), "start_at": start, "end_at": end,
        "active_members": len(active) if linked else None,
        "comparable_accounts": comparable,
        "eligible_accounts": sum(date < end for date in joined.values()),
        **{key: round(total, 2) if key in measured else None for key, total in totals.items()},
    }


def activity_group():
    group = fetch_activity_group()
    try:
        created = timestamp(group["createdAt"])
        joined = {
            item["playerId"]: timestamp(item["clientSyncJoinedAt"] or item["createdAt"])
            for item in group["memberships"]
        }
        if not joined or len(joined) != len(group["memberships"]):
            raise ValueError("Missing or duplicate members")
    except (KeyError, ValueError, TypeError) as error:
        raise WomError("Invalid activity group membership") from error

    return created, joined


def bulk_gains(start, end):
    time.sleep(3.4)  # Pace group reads even on an unkeyed worker.
    return fetch_activity_group("/bulk-gained", {
        "startDate": start.isoformat(), "endDate": end.isoformat(),
    })


def observations(rows, joined, collection, start, end):
    """One comparable pair per account. Keep a measured zero distinct from missing."""
    links = collection.roster["links"]
    # comparable_gains validates the dates, identity and counter values.
    measured = dict(comparable_gains(rows, joined, start, end))
    for row in rows:
        player = row["player"]["id"]
        link = links.get(str(player))
        if not link or player not in measured:
            continue
        gains = {
            f"{collection.categories[key]}:{key}": amount
            for key, amount in measured[player].items()
            if key in collection.categories
        }
        if gains:
            yield (link["member_id"], timestamp(row["startDate"]), timestamp(row["endDate"]),
                   {metric: value for metric, value in gains.items() if value > 0})


def save_month(rows, joined, collection, start, end, aligned=False):
    """Persist only linked members and their observations. Called inside the month transaction."""
    if not rows and any(since < end for since in joined.values()):
        raise WomError("Empty monthly WOM response")
    roster = collection.roster
    members = {}
    unlinked = 0
    for player, since in joined.items():
        if since >= end:
            continue
        link = roster["links"].get(str(player))
        if not link:
            unlinked += 1
            continue
        owner = link["member_id"]
        first = max(start, since).date().isoformat()
        if owner not in members or first < members[owner]["first"]:
            members[owner] = {**roster["members"][owner], "first": first}

    pairs = [
        [owner, before.isoformat(), after.isoformat(), gains]
        for owner, before, after, gains in observations(rows, joined, collection, start, end)
    ]
    table = ClanActivityMonthEvidence
    statement = insert(table).values(
        month=start.date().replace(day=1), aligned_ytd=aligned, start_at=start, end_at=end,
        data={"members": members, "unlinked": unlinked, "pairs": pairs},
    )
    db.session.execute(statement.on_conflict_do_update(
        index_elements=["month", "aligned_ytd"],
        set_={key: statement.excluded[key] for key in ("start_at", "end_at", "data")},
        where=table.end_at < statement.excluded.end_at,
    ))


def collect_months(links, today=None, group=None, collection=None):
    """Refresh through yesterday UTC and backfill missing months, newest first."""
    cutoff = midnight(today or datetime.now(timezone.utc).date())
    created, joined = group or activity_group()
    with db.session.begin():
        saved = {
            row.month: row for row in db.session.query(
                ClanActivityMonth.month, ClanActivityMonth.end_at, ClanActivityMonth.comparable_accounts,
            )
        }
        evidence = dict(db.session.query(
            ClanActivityMonthEvidence.month, ClanActivityMonthEvidence.end_at,
        ).filter_by(aligned_ytd=False).all()) if collection else {}
    end = cutoff
    while end > created:
        month = shift_month(end.date(), -1 if end.day == 1 else 0)
        start = max(created, midnight(month))
        needs_detail = collection is not None and (month not in evidence or evidence[month] < end)
        if month not in saved or saved[month].end_at < end or needs_detail:
            rows = bulk_gains(start, end)
            data = summarize_month(rows, joined, links, start, end)
            if month in saved and saved[month].comparable_accounts and not data["comparable_accounts"]:
                raise WomError("No comparable gains returned for a previously collected month")
            # A failed backfill resumes at the next missing month. Never hold a
            # database transaction across network calls or regress a later run.
            statement = insert(ClanActivityMonth).values(**data)
            with db.session.begin():
                if needs_detail:
                    save_month(rows, joined, collection, start, end)
                db.session.execute(statement.on_conflict_do_update(
                    index_elements=["month"],
                    set_={key: statement.excluded[key] for key in data if key != "month"},
                    where=ClanActivityMonth.end_at < statement.excluded.end_at,
                ))
        end = midnight(month)


def monthly_history():
    """A gap, missing metric or incomplete calendar month resets the trailing mean."""
    points = []
    window = []
    previous = None
    for row in ClanActivityMonth.query.order_by(ClanActivityMonth.month):
        partial = row.start_at != midnight(row.month) or row.end_at != midnight(shift_month(row.month, 1))
        total = row.ehp + row.ehb if row.ehp is not None and row.ehb is not None else None
        if previous is not None and shift_month(previous, 1) != row.month:
            window = []
        window = [*window[-2:], total] if not partial and total is not None else []
        points.append({
            "month": row.month.isoformat(), "partial": partial, "end_exclusive": row.end_at.astimezone(timezone.utc).date().isoformat(),
            "active_members": row.active_members,
            "comparable_accounts": row.comparable_accounts, "eligible_accounts": row.eligible_accounts,
            "ehp": float(row.ehp) if row.ehp is not None else None,
            "ehb": float(row.ehb) if row.ehb is not None else None,
            "total": float(total) if total is not None else None,
            "average": float(round(sum(window) / 3, 2)) if len(window) == 3 else None,
        })
        previous = row.month
    return points
