"""One-shot collector for the daily Railway cron service."""

import logging

from app import app
from services.clan_backfill import aligned_months, bootstrap_trend, bootstrap_windows
from services.clan_activity import collect_daily_report
from services.clan_efficiency import activity_group, collect_months
from services.clan_rankings import collect_rankings


def refresh():
    collection = collect_daily_report()
    if collection is None:
        return
    group = activity_group()
    # Keep each independent publication retryable, even if a different read fails.
    failures = []
    for name, task in (
        ("rolling", lambda: bootstrap_windows(collection, group)),
        ("rankings", lambda: collect_rankings(collection, group)),
        ("monthly", lambda: collect_months(collection.roster["links"], collection.collected_at.date(),
                                           group, collection)),
        ("YTD", lambda: aligned_months(collection, group)),
        ("daily trend", lambda: bootstrap_trend(collection, group)),
    ):
        try:
            task()
            logging.info("Clan activity %s finished", name)
        except Exception:
            logging.exception("Clan activity %s failed", name)
            failures.append(name)
    if failures:
        raise RuntimeError(f"Clan activity failed for {', '.join(failures)}")


if __name__ == "__main__":
    with app.app_context():
        refresh()
