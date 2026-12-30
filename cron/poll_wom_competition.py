"""Railway cron job: XP for the running bingo. Schedule in railway.wom.json."""
import os
import sys

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from app import app
from services.bingo_xp import poll_competition

if __name__ == "__main__":
    with app.app_context():
        print(f"Submitted {poll_competition()} XP gains")
