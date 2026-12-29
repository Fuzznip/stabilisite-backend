"""One-shot collector for the daily Railway cron service."""

from app import app
from services.clan_activity import collect_daily_report


if __name__ == "__main__":
    with app.app_context():
        collect_daily_report()
