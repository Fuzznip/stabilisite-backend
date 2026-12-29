"""Wise Old Man snapshots and the published daily clan activity reports."""

from sqlalchemy.dialects.postgresql import JSONB

from app import db


class ClanActivitySnapshot(db.Model):
    __tablename__ = "clan_activity_snapshots"

    player_id = db.Column(db.Integer, primary_key=True)
    observed_at = db.Column(db.DateTime(timezone=True), primary_key=True)
    metrics = db.Column(JSONB, nullable=False)


class ClanActivityReport(db.Model):
    __tablename__ = "clan_activity_reports"

    report_date = db.Column(db.Date, primary_key=True)
    collected_at = db.Column(db.DateTime(timezone=True), nullable=False)
    roster_count = db.Column(db.Integer, nullable=False)
    fresh_snapshots = db.Column(db.Integer, nullable=False)
    windows = db.Column(JSONB, nullable=False)
