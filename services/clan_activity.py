"""Publish rolling activity summaries for the in-game clan roster."""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert

from app import db
from helper.wise_old_man import WomError, fetch_group_bulk_hiscores
from models.clan_activity import ClanActivityInterval, ClanActivityReport, ClanActivitySnapshot
from models.clan_roster import ClanAccount
from models.models import Users
from services.clan_engagement import FRESHNESS, interval_query, member_evidence, rolling_window

logger = logging.getLogger(__name__)

WINDOW_DAYS = (7, 30)
# Application-specific PostgreSQL advisory lock, released at transaction end.
COLLECTION_LOCK = 379022154789
METRIC_FIELDS = {"skills": "experience", "bosses": "kills", "activities": "score"}
EXCLUDED_METRICS = {"overall", "clue_scrolls_all"}


@dataclass(frozen=True)
class Snapshot:
    player_id: int
    observed_at: datetime
    metrics: dict


def normalize_snapshots(payload, collected_at):
    if not isinstance(payload, list):
        raise WomError("Expected a list of group hiscores snapshots")

    snapshots = {}
    for entry in payload:
        try:
            player_id = entry["player"]["id"]
            snapshot = entry["data"]
            if snapshot is None:
                continue
            if type(player_id) is not int or snapshot["playerId"] != player_id:
                raise ValueError("Conflicting WOM player IDs")
            observed_at = datetime.fromisoformat(snapshot["createdAt"])
            if observed_at.tzinfo is None or observed_at > collected_at:
                raise ValueError("Invalid WOM snapshot timestamp")
            data = snapshot["data"]
            metrics = {}
            for category, field in METRIC_FIELDS.items():
                for metric, stats in data[category].items():
                    value = stats[field]
                    if metric in EXCLUDED_METRICS or type(value) is not int or value < 0:
                        continue
                    metrics[f"{category}:{metric}"] = value
            if metrics:
                key = (player_id, observed_at)
                if key in snapshots and snapshots[key].metrics != metrics:
                    raise ValueError("Conflicting WOM snapshots")
                snapshots[key] = Snapshot(player_id, observed_at, metrics)
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise WomError("Group hiscores contained an invalid snapshot") from error
    return list(snapshots.values())


def capture_roster(rows, previous, collected_at):
    """Freeze the account ownership and display names used to classify this refresh."""
    links = {}
    members = {}
    unlinked = 0
    for player_id, member_id, rsn, joined_at in rows:
        if member_id is None:
            unlinked += 1
            continue
        member_id = str(member_id)
        members[member_id] = {
            "rsn": rsn,
            "joined_on": joined_at.date().isoformat() if joined_at else None,
        }
        player_key = str(player_id)
        last_link = previous.get(player_key)
        links[player_key] = (
            last_link if last_link and last_link["member_id"] == member_id
            else {"member_id": member_id, "since": collected_at.isoformat()}
        )
    return {"members": members, "links": links, "unlinked_accounts": unlinked}


def record_observations(matching, links):
    """Record source snapshots and compare adjacent observations under one ownership."""
    previous = {
        row.player_id: row
        for row in ClanActivitySnapshot.query.filter(ClanActivitySnapshot.player_id.in_(matching))
        .distinct(ClanActivitySnapshot.player_id)
        .order_by(ClanActivitySnapshot.player_id, ClanActivitySnapshot.observed_at.desc())
    }
    snapshots = []
    intervals = []
    for player_id, after in matching.items():
        before = previous.get(player_id)
        if before and before.observed_at >= after.observed_at:
            continue
        link = links.get(str(player_id))
        linked_since = datetime.fromisoformat(link["since"]) if link else None
        snapshots.append({**vars(after), "link_observed_at": linked_since})
        if not link or before is None or before.link_observed_at != linked_since:
            continue
        # An update already older than this ownership observation gives us a baseline,
        # but two updates predating the link do not show gains during the recorded link.
        if before.observed_at < linked_since and after.observed_at < linked_since:
            continue
        common = before.metrics.keys() & after.metrics.keys()
        if not common:
            continue
        gains = {
            metric: after.metrics[metric] - before.metrics[metric]
            for metric in common if after.metrics[metric] > before.metrics[metric]
        }
        intervals.append({
            "player_id": player_id,
            "member_id": link["member_id"],
            "previous_at": before.observed_at,
            "observed_at": after.observed_at,
            "gains": gains,
        })
    # The enclosing advisory lock serializes these inserts with the daily report.
    if snapshots:
        db.session.execute(insert(ClanActivitySnapshot), snapshots)
    if intervals:
        db.session.execute(insert(ClanActivityInterval), intervals)


@dataclass(frozen=True)
class DailyCollection:
    collected_at: datetime
    roster: dict
    categories: dict


def collect_daily_report(collected_at=None):
    payload = fetch_group_bulk_hiscores()
    collected_at = collected_at or datetime.now(timezone.utc)
    snapshots = normalize_snapshots(payload, collected_at)

    with db.session.begin():
        if not db.session.execute(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": COLLECTION_LOCK}).scalar_one():
            logger.info("Another clan activity collection is already running")
            return
        latest = ClanActivityReport.query.order_by(ClanActivityReport.report_date.desc()).first()
        if latest and latest.collected_at >= collected_at:
            logger.info("A newer clan activity report was already collected")
            return
        rows = (
            db.session.query(ClanAccount.wom_player_id, Users.id, Users.runescape_name, Users.join_date)
            .outerjoin(Users, (Users.id == ClanAccount.user_id) & Users.is_active.is_(True))
            .filter(ClanAccount.in_clan.is_(True))
            .all()
        )
        roster_ids = {row.wom_player_id for row in rows}
        matching = {
            snapshot.player_id: snapshot
            for snapshot in sorted(snapshots, key=lambda snapshot: snapshot.observed_at)
            if snapshot.player_id in roster_ids
        }
        if not matching:
            raise WomError("No bulk hiscores snapshots matched the active clan roster")

        previous_links = latest.member_roster["links"] if latest and latest.member_roster else {}
        roster = capture_roster(rows, previous_links, collected_at)
        record_observations(matching, roster["links"])
        fresh_snapshots = sum(snapshot.observed_at >= collected_at - FRESHNESS for snapshot in matching.values())
        members = roster["members"]
        cutoff = collected_at - timedelta(days=max(WINDOW_DAYS))
        recent = interval_query(cutoff, collected_at + timedelta(microseconds=1)).filter(
            ClanActivityInterval.member_id.in_(members)
        ).all()
        windows = {}
        for days in WINDOW_DAYS:
            start = collected_at - timedelta(days=days)
            evidence = member_evidence((row for row in recent if row.previous_at >= start), members)
            windows[str(days)] = rolling_window(members, evidence, start, collected_at)

        report = insert(ClanActivityReport).values(
            report_date=collected_at.date(),
            collected_at=collected_at,
            roster_count=len(rows),
            fresh_snapshots=fresh_snapshots,
            windows=windows,
            member_roster=roster,
        )
        db.session.execute(report.on_conflict_do_update(
            index_elements=["report_date"],
            set_={
                "collected_at": report.excluded.collected_at,
                "roster_count": report.excluded.roster_count,
                "fresh_snapshots": report.excluded.fresh_snapshots,
                "windows": report.excluded.windows,
                "member_roster": report.excluded.member_roster,
            },
        ))
    logger.info("Collected clan activity for %s; %d/%d fresh snapshots", collected_at.date(), fresh_snapshots, len(rows))
    # Bulk gains are flat. Use WOM’s hiscores schema to classify even counters
    # that are unranked on some accounts, including newly introduced content.
    categories = {
        metric: category
        for entry in payload if entry["data"] is not None
        for category in METRIC_FIELDS
        for metric in entry["data"]["data"][category]
        if metric not in EXCLUDED_METRICS
    }
    return DailyCollection(collected_at, roster, categories)
