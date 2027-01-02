"""Publish the three rolling member leaderboards and their like-for-like ranks."""

from collections import Counter, defaultdict
from datetime import timedelta

from app import db
from helper.wise_old_man import WomError
from models.clan_activity import ClanActivityReport
from services.clan_efficiency import bulk_gains, comparable_gains
from services.clan_engagement import midnight

DAYS = (30, 60, 90)
METRICS = ("total", "ehp", "ehb")


def member_scores(rows, joined, links, start, end):
    """Sum all eligible accounts for an owner before rounding or ranking."""
    gains = defaultdict(Counter)
    unlinked = comparable = 0
    for player, measured in comparable_gains(rows, joined, start, end):
        comparable += 1
        if "ehp" not in measured or "ehb" not in measured:
            continue
        link = links.get(str(player))
        if not link:
            unlinked += 1
            continue
        gains[link["member_id"]].update(measured)

    if comparable and not gains and not unlinked:
        raise WomError("Missing efficiency measurements in WOM rankings")
    scores = {}
    for owner, counters in gains.items():
        ehp = round(counters.pop("ehp"), 2)
        ehb = round(counters.pop("ehb"), 2)
        if not any(counters.values()):
            continue  # Changes in efficiency alone don't establish activity.
        scores[owner] = {
            "ehp": ehp, "ehb": ehb, "total": round(ehp + ehb, 2), "rank": {},
        }
    for metric in METRICS:
        previous = None
        for i, row in enumerate(sorted(scores.values(), key=lambda row: -row[metric]), 1):
            if row[metric] != previous:
                place, previous = i, row[metric]
            row["rank"][metric] = place
    return scores, gains, unlinked


def highlights(counters, categories):
    result = {"skills": [], "bosses": [], "activities": []}
    for metric, gain in counters.most_common():
        category = categories.get(metric)
        if gain and category in result and len(result[category]) < 3:
            result[category].append({"metric": metric, "gain": gain})
    return result


def leaderboard(days, cutoff, collection, group):
    created, joined = group
    members = collection.roster["members"]
    links = collection.roster["links"]

    def window(end):
        start = max(created, end - timedelta(days=days))
        if start >= end:
            return {}, {}, 0
        rows = bulk_gains(start, end)
        if not rows and any(date < end for date in joined.values()):
            raise WomError("Empty WOM ranking response")
        return member_scores(rows, joined, links, start, end)

    current, gains, unlinked = window(cutoff)
    prior = {}
    for offset in DAYS:
        scores, _, _ = window(cutoff - timedelta(days=offset))
        prior[str(offset)] = {owner: row["rank"] for owner, row in scores.items()}

    rows = []
    for owner, score in current.items():
        rows.append({
            **score,
            "name": members[owner]["rsn"],
            "previous": {key: ranks.get(owner) for key, ranks in prior.items()},
            "gains": highlights(gains[owner], collection.categories),
        })

    rows.sort(key=lambda row: (-row["total"], row["name"].casefold()))
    shares = {}
    for metric in METRICS:
        amounts = sorted((row[metric] for row in rows), reverse=True)
        total = sum(amounts)
        shares[metric] = round(100 * sum(amounts[:10]) / total, 1) if total else None
    return {
        "start": max(created, cutoff - timedelta(days=days)).date().isoformat(),
        "unlinked": unlinked, "top_ten_share": shares, "rows": rows,
    }


def collect_rankings(collection, group):
    """Never mix partial results from two runs, or hold a transaction during reads."""
    day = collection.collected_at.date()
    report = {
        "through": (day - timedelta(days=1)).isoformat(),
        "windows": {str(days): leaderboard(days, midnight(day), collection, group) for days in DAYS},
    }
    with db.session.begin():
        # A newer daily run may have replaced this roster during the bulk reads.
        ClanActivityReport.query.filter_by(
            report_date=day, collected_at=collection.collected_at,
        ).update({"rankings": report}, synchronize_session=False)
