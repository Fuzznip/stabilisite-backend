"""Staff-only access to the published clan activity summaries."""

import hmac
import os
from datetime import datetime, timedelta, timezone

from flask import jsonify, request
from sqlalchemy import func

from app import app, db
from models.clan_activity import ClanActivityReport, ClanActivityTrendEstimate
from models.models import Users
from services.clan_efficiency import monthly_history
from services.clan_engagement import COMPARISONS, build_comparison


def private_response(data, status=200):
    response = jsonify(data)
    response.headers["Cache-Control"] = "private, no-store"
    return response, status


@app.get("/clan/activity")
def clan_activity():
    # Only the website server may assert a Discord identity for this endpoint.
    secret = os.getenv("CLAN_ACTIVITY_API_KEY", "")
    supplied = request.headers.get("X-Clan-Activity-Key", "")
    if not secret or not hmac.compare_digest(supplied.encode(), secret.encode()):
        return private_response({"error": "Activity dashboard unavailable"}, 403)
    discord_id = request.headers.get("X-Staff-Discord-Id")
    if not discord_id or not Users.query.filter_by(
        discord_id=discord_id, is_admin=True, is_active=True
    ).first():
        return private_response({"error": "Staff access required"}, 403)

    mode = request.args.get("compare", "month")
    if mode not in COMPARISONS:
        return private_response({"error": "Unknown comparison period"}, 400)
    reports = ClanActivityReport.query.filter(ClanActivityReport.member_roster.is_not(None))
    latest = reports.order_by(ClanActivityReport.report_date.desc()).first()
    today = datetime.now(timezone.utc).date()
    first_day = db.session.query(func.min(ClanActivityReport.report_date)).filter(
        ClanActivityReport.member_roster.is_not(None)
    ).scalar()
    # Match the YTD cutoff to the last published UTC day between cron runs.
    as_of = latest.report_date if latest and mode == "ytd" else today
    comparison = build_comparison(mode, as_of, first_day, latest.report_date if latest else None)
    if latest is None:
        return private_response({"latest": None, "history": [], "monthly": [], "rankings": None, "comparison": comparison})

    # The daily report may already be visible while WOM comparisons are running.
    rankings = db.session.query(ClanActivityReport.rankings).filter(
        ClanActivityReport.report_date <= latest.report_date,
        ClanActivityReport.rankings.is_not(None),
    ).order_by(ClanActivityReport.report_date.desc()).limit(1).scalar()
    cutoff = today - timedelta(days=29)
    recorded = db.session.query(
        ClanActivityReport.report_date,
        ClanActivityReport.windows["7"]["active_members"].as_integer(),
        ClanActivityReport.windows["30"]["active_members"].as_integer(),
        ClanActivityReport.windows["7"]["reconstructed_through"].as_string(),
        ClanActivityReport.windows["30"]["reconstructed_through"].as_string(),
    ).filter(
        ClanActivityReport.member_roster.is_not(None),
        ClanActivityReport.report_date.between(cutoff, today),
    ).order_by(ClanActivityReport.report_date).all()

    history = {
        day: {"date": day.isoformat(), "active_7": week, "active_30": month,
              "estimated_7": bool(week_end), "estimated_30": bool(month_end)}
        for day, week, month, week_end, month_end in recorded
    }
    for estimate in ClanActivityTrendEstimate.query.filter(
        ClanActivityTrendEstimate.report_date.between(cutoff, today),
        ClanActivityTrendEstimate.active_members.is_not(None),
    ):
        day = estimate.report_date
        point = history.setdefault(day, {"date": day.isoformat(), "active_7": None, "active_30": None})
        key = f"active_{estimate.days}"
        if point[key] is None:
            point[key] = estimate.active_members
            point[f"estimated_{estimate.days}"] = True

    return private_response({
        "latest": {
            "date": latest.report_date.isoformat(),
            "collected_at": latest.collected_at.isoformat(),
            "roster_count": latest.roster_count,
            "linked_members": len(latest.member_roster["members"]),
            "unlinked_accounts": latest.member_roster["unlinked_accounts"],
            "fresh_snapshots": latest.fresh_snapshots,
            "windows": latest.windows,
        },
        "monthly": monthly_history(),
        "rankings": rankings,
        "history": [history[day] for day in sorted(history)],
        "comparison": comparison,
    })
