"""Staff-only access to the published clan activity summaries."""

import hmac
import os
from datetime import datetime, timedelta, timezone

from flask import jsonify, request

from app import app, db
from models.clan_activity import ClanActivityReport
from models.models import Users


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

    latest = ClanActivityReport.query.order_by(ClanActivityReport.report_date.desc()).first()
    if latest is None:
        return private_response({"latest": None, "history": []})

    today = datetime.now(timezone.utc).date()
    cutoff = today - timedelta(days=29)
    history = db.session.query(
        ClanActivityReport.report_date,
        ClanActivityReport.windows["7"]["active_accounts"].as_integer(),
        ClanActivityReport.windows["30"]["active_accounts"].as_integer(),
    ).filter(
        ClanActivityReport.report_date.between(cutoff, today)
    ).order_by(ClanActivityReport.report_date).all()

    return private_response({
        "latest": {
            "date": latest.report_date.isoformat(),
            "collected_at": latest.collected_at.isoformat(),
            "roster_count": latest.roster_count,
            "fresh_snapshots": latest.fresh_snapshots,
            "windows": latest.windows,
        },
        "history": [
            {"date": day.isoformat(), "active_7": active_7, "active_30": active_30}
            for day, active_7, active_30 in history
        ],
    })
