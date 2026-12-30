"""Feeds XP from a Wise Old Man competition into the running bingo."""
import logging
import os
from datetime import datetime, timezone

from sqlalchemy import func

from app import db
from event_handlers.bingo.bingo import bingo_handler
from event_handlers.event_handler import EventSubmission
from helper import wise_old_man
from models.new_events import Action, Event

METRICS = ("mining", "woodcutting", "overall")
SOURCE = "wom_competition"


def poll_competition() -> int:
    """Submit the XP each player gained since the last poll. Returns how many gains were submitted."""
    competition_id = os.getenv("WOM_COMPETITION_ID")
    if not competition_id:
        logging.info("[WOM] WOM_COMPETITION_ID is not set, skipping")
        return 0
    now = datetime.now(timezone.utc)
    if not Event.query.filter(Event.type == "bingo", Event.start_date <= now, Event.end_date >= now).first():
        logging.info("[WOM] No running bingo, skipping")
        return 0

    submitted = 0
    for metric in METRICS:
        for gain in wise_old_man.fetch_competition_gains(competition_id, metric):
            submitted += _submit(competition_id, metric, gain)

    # Wise Old Man refreshes in the background, so this is for the next poll.
    try:
        wise_old_man.request_competition_update(competition_id, os.getenv("WOM_COMPETITION_VERIFICATION_CODE", ""))
    except wise_old_man.WomError as error:
        logging.warning(f"[WOM] {error}")
    return submitted


def _submit(competition_id: str, metric: str, gain: wise_old_man.WomGain) -> int:
    # Each poll saves an action whose value is the player's total so far, and
    # whose request_id names it, so a gain can't be counted twice.
    prefix = f"wom-{competition_id}-{gain['player_id']}-{metric}-"
    previous = (
        db.session.query(func.max(Action.value))
        .filter(Action.request_id.startswith(prefix, autoescape=True)).scalar() or 0
    )
    if gain["gained"] <= previous:
        return 0
    try:
        bingo_handler(EventSubmission(
            rsn=gain["rsn"], id=None, trigger=metric, source=SOURCE, quantity=gain["gained"] - previous,
            totalValue=gain["gained"], img_path=None, type="SKILL", request_id=f"{prefix}{gain['gained']}",
        ))
    except Exception:
        db.session.rollback()
        logging.exception(f"[WOM] Could not submit {metric} XP for {gain['rsn']}")
        return 0
    return 1
