"""Wise Old Man snapshots and the published daily clan activity reports."""

from sqlalchemy.dialects.postgresql import JSONB

from app import db


class ClanActivitySnapshot(db.Model):
    __tablename__ = "clan_activity_snapshots"

    player_id = db.Column(db.Integer, primary_key=True)
    observed_at = db.Column(db.DateTime(timezone=True), primary_key=True)
    metrics = db.Column(JSONB, nullable=False)
    link_observed_at = db.Column(db.DateTime(timezone=True))


class ClanActivityReport(db.Model):
    __tablename__ = "clan_activity_reports"

    report_date = db.Column(db.Date, primary_key=True)
    collected_at = db.Column(db.DateTime(timezone=True), nullable=False)
    roster_count = db.Column(db.Integer, nullable=False)
    fresh_snapshots = db.Column(db.Integer, nullable=False)
    windows = db.Column(JSONB, nullable=False)
    member_roster = db.Column(JSONB)
    rankings = db.deferred(db.Column(JSONB))


class ClanActivityInterval(db.Model):
    """Comparable WOM snapshots recorded under the same account ownership."""

    __tablename__ = "clan_activity_intervals"

    player_id = db.Column(db.Integer, primary_key=True)
    observed_at = db.Column(db.DateTime(timezone=True), primary_key=True, index=True)
    previous_at = db.Column(db.DateTime(timezone=True), nullable=False)
    member_id = db.Column(db.String(36), nullable=False, index=True)
    gains = db.Column(JSONB, nullable=False)


class ClanActivityMonth(db.Model):
    """One aggregate per UTC calendar month, without individual player data."""

    __tablename__ = "clan_activity_months"

    month = db.Column(db.Date, primary_key=True)
    start_at = db.Column(db.DateTime(timezone=True), nullable=False)
    end_at = db.Column(db.DateTime(timezone=True), nullable=False)
    active_members = db.Column(db.Integer)
    comparable_accounts = db.Column(db.Integer, nullable=False)
    eligible_accounts = db.Column(db.Integer, nullable=False)
    ehp = db.Column(db.Numeric(14, 2))
    ehb = db.Column(db.Numeric(14, 2))


class ClanActivityMonthEvidence(db.Model):
    """Reconstructed snapshots stay separate from recorded daily membership."""

    __tablename__ = "clan_activity_month_evidence"

    month = db.Column(db.Date, primary_key=True)
    aligned_ytd = db.Column(db.Boolean, primary_key=True)
    start_at = db.Column(db.DateTime(timezone=True), nullable=False)
    end_at = db.Column(db.DateTime(timezone=True), nullable=False)
    data = db.Column(JSONB, nullable=False)


class ClanActivityTrendEstimate(db.Model):
    """Historical rolling counts only. Never treated as a recorded roster or daily report."""

    __tablename__ = "clan_activity_trend_estimates"

    report_date = db.Column(db.Date, primary_key=True)
    days = db.Column(db.SmallInteger, primary_key=True)
    active_members = db.Column(db.Integer)
