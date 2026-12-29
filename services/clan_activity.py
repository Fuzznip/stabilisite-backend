"""Publish rolling activity summaries for the in-game clan roster."""

import logging
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert

from app import db
from helper.wise_old_man import WomError, fetch_group_bulk_hiscores
from models.clan_activity import ClanActivityReport, ClanActivitySnapshot
from models.clan_roster import ClanAccount

logger = logging.getLogger(__name__)

WINDOW_DAYS = (7, 30)
FRESHNESS = timedelta(hours=36)
# Application-specific PostgreSQL advisory lock, released at transaction end.
COLLECTION_LOCK = 379022154789
METRIC_FIELDS = {"skills": "experience", "bosses": "kills", "activities": "score"}
EXCLUDED_METRICS = {"overall", "clue_scrolls_all"}
RAIDS = {
    "chambers_of_xeric",
    "chambers_of_xeric_challenge_mode",
    "the_fractured_archive",
    "theatre_of_blood",
    "theatre_of_blood_hard_mode",
    "tombs_of_amascut",
    "tombs_of_amascut_expert",
}
CATEGORIES = ("skills", "raids", "bosses", "activities")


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


def summarize_window(roster, snapshots_by_player, collected_at, days):
    start = collected_at - timedelta(days=days)
    observed = 0
    covered = 0
    members = []
    metric_gains = Counter()
    metric_accounts = Counter()

    for player_id, rsn in roster.items():
        snapshots = [row for row in snapshots_by_player.get(player_id, ()) if start <= row.observed_at <= collected_at]
        first_comparable = last_comparable = None
        gains = Counter()
        for before, after in zip(snapshots, snapshots[1:]):
            common = before.metrics.keys() & after.metrics.keys()
            # A snapshot without any shared ranked counters gives no activity evidence.
            if not common:
                continue
            first_comparable = first_comparable or before.observed_at
            last_comparable = after.observed_at
            for metric in common:
                delta = after.metrics[metric] - before.metrics[metric]
                if delta > 0:
                    gains[metric] += delta
        if first_comparable is not None:
            observed += 1
            if first_comparable <= start + FRESHNESS and last_comparable >= collected_at - FRESHNESS:
                covered += 1
        if not gains:
            continue

        metric_gains.update(gains)
        metric_accounts.update(gains.keys())
        member_gains = {category: [] for category in CATEGORIES}
        for metric in sorted(gains, key=lambda name: (-gains[name], name)):
            member_gains[metric_category(metric)].append({"metric": metric.split(":", 1)[1], "gain": gains[metric]})
        members.append({
            "rsn": rsn,
            "gains": {category: rows[:3] for category, rows in member_gains.items()},
        })

    activity = {category: [] for category in CATEGORIES}
    for metric in sorted(metric_gains, key=lambda name: (-metric_accounts[name], name)):
        activity[metric_category(metric)].append(
            {"metric": metric.split(":", 1)[1], "accounts": metric_accounts[metric], "gain": metric_gains[metric]}
        )
    return {
        "active_accounts": len(members) if observed else None,
        "observed_accounts": observed,
        "covered_accounts": covered,
        "activity": activity,
        "members": sorted(members, key=lambda row: row["rsn"].casefold()),
    }


# Classification is assigned at ingest through the WOM metric keys. All skills
# are defined by WOM's skill category, so retain that category in the stored key.
def metric_category(key):
    category, metric = key.split(":", 1)
    return "raids" if metric in RAIDS and category == "bosses" else category


def collect_daily_report():
    payload = fetch_group_bulk_hiscores()
    collected_at = datetime.now(timezone.utc)
    snapshots = normalize_snapshots(payload, collected_at)

    with db.session.begin():
        if not db.session.execute(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": COLLECTION_LOCK}).scalar_one():
            logger.info("Another clan activity collection is already running")
            return
        roster = dict(
            db.session.query(ClanAccount.wom_player_id, ClanAccount.rsn)
            .filter(ClanAccount.in_clan.is_(True))
            .all()
        )
        matching = [snapshot for snapshot in snapshots if snapshot.player_id in roster]
        if not matching:
            raise WomError("No bulk hiscores snapshots matched the active clan roster")

        db.session.execute(
            insert(ClanActivitySnapshot)
            .values([vars(snapshot) for snapshot in matching])
            .on_conflict_do_nothing(index_elements=["player_id", "observed_at"])
        )
        cutoff = collected_at - timedelta(days=max(WINDOW_DAYS))
        recent = (
            db.session.query(ClanActivitySnapshot)
            .filter(
                ClanActivitySnapshot.player_id.in_(roster),
                ClanActivitySnapshot.observed_at >= cutoff,
                ClanActivitySnapshot.observed_at <= collected_at,
            )
            .order_by(ClanActivitySnapshot.observed_at)
        )
        by_player = defaultdict(list)
        for snapshot in recent:
            by_player[snapshot.player_id].append(snapshot)

        fresh_snapshots = len({
            snapshot.player_id for snapshot in matching if snapshot.observed_at >= collected_at - FRESHNESS
        })
        summary = insert(ClanActivityReport).values(
            report_date=collected_at.date(),
            collected_at=collected_at,
            roster_count=len(roster),
            fresh_snapshots=fresh_snapshots,
            windows={
                str(days): summarize_window(roster, by_player, collected_at, days) for days in WINDOW_DAYS
            },
        )
        db.session.execute(summary.on_conflict_do_update(
            index_elements=["report_date"],
            set_={
                "collected_at": summary.excluded.collected_at,
                "roster_count": summary.excluded.roster_count,
                "fresh_snapshots": summary.excluded.fresh_snapshots,
                "windows": summary.excluded.windows,
            },
            where=ClanActivityReport.collected_at < summary.excluded.collected_at,
        ))
    logger.info("Collected clan activity for %s; %d/%d fresh snapshots", collected_at.date(), fresh_snapshots, len(roster))
