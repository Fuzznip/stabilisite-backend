"""Build linked WOM evidence without manufacturing daily observations."""

from datetime import timedelta, timezone

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert

from app import db
from helper.wise_old_man import WomError
from models.clan_activity import ClanActivityReport, ClanActivityTrendEstimate
from services.clan_efficiency import bulk_gains, observations, save_month
from services.clan_engagement import comparison_periods, member_evidence, midnight, rolling_window


def aligned_months(collection, group):
    """Prior YTD periods must stop on the matching day, never include the full last month."""
    created, joined = group
    for period in set(comparison_periods(collection.collected_at.astimezone(timezone.utc).date(), "ytd")[1:]):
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
    day = collection.collected_at.astimezone(timezone.utc).date()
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


def bootstrap_trend(collection, group):
    """Fill missing pre-launch rolling counts once, newest first. Leave outages visible."""
    created, joined = group
    today = collection.collected_at.astimezone(timezone.utc).date()
    cutoff = today - timedelta(days=29)
    with db.session.begin():
        first = db.session.query(func.min(ClanActivityReport.report_date)).filter(
            ClanActivityReport.member_roster.is_not(None)
        ).scalar()
        if first is None or first < cutoff or not collection.roster["links"]:
            return
        saved = set(db.session.query(
            ClanActivityTrendEstimate.report_date, ClanActivityTrendEstimate.days,
        ).filter(ClanActivityTrendEstimate.report_date >= cutoff).all())
        baseline = db.session.get(ClanActivityReport, first).windows

    for offset in range(1, 30):
        day = today - timedelta(days=offset)
        if day > first:
            continue
        end = midnight(day)
        for days in (7, 30):
            if (day, days) in saved or (day == first and baseline[str(days)]["active_members"] is not None):
                continue
            start = end - timedelta(days=days)
            if start < created:
                continue
            rows = bulk_gains(start, end)
            if not rows:
                raise WomError("Empty historical rolling WOM response")
            active = set()
            comparable = False
            for owner, _, _, gains in observations(rows, joined, collection, start, end):
                comparable = True
                if gains:
                    active.add(owner)
            with db.session.begin():
                db.session.execute(insert(ClanActivityTrendEstimate).values(
                    report_date=day, days=days, active_members=len(active) if comparable else None,
                ).on_conflict_do_nothing())
