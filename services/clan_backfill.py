"""Build linked WOM evidence without manufacturing daily observations."""

from datetime import timedelta

from sqlalchemy import func

from app import db
from helper.wise_old_man import WomError
from models.clan_activity import ClanActivityReport
from services.clan_efficiency import bulk_gains, observations, save_month
from services.clan_engagement import comparison_periods, member_evidence, midnight, rolling_window


def aligned_months(collection, group):
    """Prior YTD periods must stop on the matching day, never include the full last month."""
    created, joined = group
    for period in set(comparison_periods(collection.collected_at.date(), "ytd")[1:]):
        end = midnight(period.end)
        start = max(created, end.replace(day=1))
        if start >= end:
            continue
        rows = bulk_gains(start, end)
        with db.session.begin():
            save_month(rows, joined, collection, start, end, aligned=True)


def bootstrap_windows(collection, group):
    """Use complete UTC days while each rolling window is gathering its first daily reports."""
    created, joined = group
    day = collection.collected_at.date()
    end = midnight(day)
    with db.session.begin():
        first = db.session.query(func.min(ClanActivityReport.report_date)).filter(
            ClanActivityReport.member_roster.is_not(None)
        ).scalar()
    members = collection.roster["members"]
    for days in (7, 30):
        start = max(created, end - timedelta(days=days))
        if start >= end or (first and (day - first).days >= days):
            continue
        rows = bulk_gains(start, end)
        if not rows:
            raise WomError("Empty rolling WOM response")
        facts = member_evidence(observations(rows, joined, collection, start, end), members)
        if not facts:
            continue
        window = rolling_window(members, facts, start, end)
        window["reconstructed_through"] = (day - timedelta(days=1)).isoformat()
        with db.session.begin():
            report = ClanActivityReport.query.filter_by(
                report_date=day, collected_at=collection.collected_at,
            ).with_for_update().first()
            if report:
                report.windows = {**report.windows, str(days): window}
