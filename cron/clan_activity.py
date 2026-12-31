"""One-shot collector for the daily Railway cron service."""

from app import app
from services.clan_activity import collect_daily_report
from services.clan_efficiency import collect_months


if __name__ == "__main__":
    with app.app_context():
        links = collect_daily_report()
        if links is not None:
            collect_months(links)
