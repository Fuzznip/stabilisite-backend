"""One-shot collector for the daily Railway cron service."""

from app import app
from services.clan_activity import collect_daily_report
from services.clan_efficiency import activity_group, collect_months
from services.clan_rankings import collect_rankings


def refresh():
    collection = collect_daily_report()
    if collection is None:
        return
    group = activity_group()
    try:
        collect_rankings(collection, group)
    finally:
        # A failed comparison must not prevent the independent monthly backfill.
        collect_months(collection.roster["links"], collection.collected_at.date(), group)


if __name__ == "__main__":
    with app.app_context():
        refresh()
