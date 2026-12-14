"""Start a trial when staff accept a clan application on the website.

Acceptance is the moment the trial clock starts. Failing to start a trial must
never fail the acceptance itself, so every problem is logged and swallowed.
"""
import logging
import os

from services.trial_board import TrialBoard
from services.trial_board_api import Settings
from services.trial_board_windows import RuleError

log = logging.getLogger(__name__)

DEFAULT_SESSION_MINUTES = 60


def start_trial_for_application(engine, application):
    """Return the new trial, or None when the feature is off or it could not start."""
    if os.getenv('TRIAL_BOARD_ENABLED', 'false').lower() != 'true':
        return None
    try:
        settings = Settings.from_env()
        channel = int(application.discord_channel_id) if application.discord_channel_id else None
        # A member who leaves and is re-accepted reuses their application row,
        # so the verdict time keeps each acceptance a distinct request.
        key = f'application:{application.id}:{int(application.verdict_timestamp.timestamp())}'
        board = TrialBoard(engine, shared_pool=settings.shared_pool)
        # Created even while paused: the deadline runs from acceptance and the
        # queued messages wait until staff resume the board.
        return board.create(int(application.user_id), channel, 'normal', DEFAULT_SESSION_MINUTES,
                            settings.trial_days, None, external_key=key, allow_paused=True)
    except RuleError as error:
        log.warning('No trial started for application %s: %s', application.id, error)
    except Exception as error:
        log.error('Trial start failed for application %s (%s)', application.id, type(error).__name__)
    return None
