"""Test mode: a bingo scores before it starts, then its results are wiped.

The event's own dates never change. A test is over when an admin ends it, or
when the board opens to members, whichever comes first.
"""
import logging
import random
from datetime import datetime, timezone

from sqlalchemy import and_, exists, or_
from sqlalchemy.orm import aliased

from app import db
from models.models import Users
from models.new_events import (
    BingoPlatinumAward, ChallengeStatus, Event, TaskStatus, Team, TeamMember, TileStatus,
)

EXISTING, CLAN, ADMINS = 'existing', 'clan', 'admins'
MAX_TEAMS = 8
TEAM_COLORS = ('#E06C5B', '#5B9BE0', '#6BBF73', '#E0B45B', '#A97BE0', '#5BC8C8', '#E07BB4', '#9AA3AD')


class TestModeError(Exception):
    """The message is shown to the admin."""


def ends_at(event: Event) -> datetime:
    """Members can open the board from its release, so no test points may be left by then."""
    return min(event.start_date, event.release_date or event.start_date)


def running_bingo() -> Event | None:
    """The bingo that scores right now: the real one, or one being tested."""
    finish_due_tests()
    now = datetime.now(timezone.utc)
    return (
        Event.query.filter(Event.type == 'bingo', or_(
            and_(Event.start_date <= now, Event.end_date >= now),
            Event.test_started_at.isnot(None),
        ))
        # A real event always wins over a test.
        .order_by(Event.test_started_at.isnot(None)).first()
    )


def event_teams(event_id):
    """The teams playing: a test's own teams while it has any, otherwise the real ones."""
    other = aliased(Team)
    has_test_teams = exists().where(other.event_id == event_id, other.is_test.is_(True))
    return Team.query.filter(Team.event_id == event_id, Team.is_test == has_test_teams)


def start(event_id, players: str, team_count: int, thread_id: str | None) -> Event:
    """Start scoring now. `players` is existing (the event's teams), clan or admins (random teams)."""
    finish_due_tests()
    event = Event.query.filter_by(id=event_id).with_for_update().first()
    try:
        _check_can_start(event)
        if players == EXISTING:
            if not Team.query.filter_by(event_id=event.id).first():
                raise TestModeError('This event has no teams yet. Pick random teams instead.')
        else:
            _create_test_teams(event, players, team_count)
    except TestModeError:
        db.session.rollback()
        raise
    event.test_started_at = datetime.now(timezone.utc)
    event.test_thread_id = thread_id
    db.session.commit()
    logging.info(f"[TEST MODE] Started for {event.name!r} with {players} teams")
    return event


def _check_can_start(event: Event):
    now = datetime.now(timezone.utc)
    if event.type != 'bingo':
        raise TestModeError('Only bingos can be tested.')
    if event.test_started_at:
        raise TestModeError('A test is already running.')
    if now >= ends_at(event):
        raise TestModeError('This bingo is already open to members, so it can no longer be tested.')
    other = Event.query.filter(
        Event.id != event.id, Event.type == 'bingo',
        or_(Event.test_started_at.isnot(None), and_(Event.start_date < ends_at(event), Event.end_date >= now)),
    ).first()
    if other:
        raise TestModeError(f'{other.name} is running or starts first, and only one bingo can score at a time.')
    # Ending the test resets every team to 0, so nothing earned may be there already.
    if Team.query.filter(Team.event_id == event.id, Team.points != 0).first():
        raise TestModeError('Teams already have points, and ending a test would wipe them.')


def _create_test_teams(event: Event, players: str, team_count: int):
    query = db.session.query(Users.id).filter(Users.is_active.is_(True))
    query = query.filter(Users.is_admin.is_(True) if players == ADMINS else Users.is_member.is_(True))
    user_ids = [row[0] for row in query]
    if len(user_ids) < team_count:
        raise TestModeError(f'There are only {len(user_ids)} players for {team_count} teams.')
    random.shuffle(user_ids)
    teams = [Team(event_id=event.id, name=f'Test Team {n + 1}', color=TEAM_COLORS[n], is_test=True)
             for n in range(team_count)]
    db.session.add_all(teams)
    db.session.flush()
    db.session.add_all([TeamMember(team_id=teams[n % team_count].id, user_id=user_id)
                        for n, user_id in enumerate(user_ids)])


def finish(event_id) -> bool:
    """End a test and wipe its results. False when none was running."""
    # Locked, so two requests can't both finish it and wipe what came after the first.
    event = Event.query.filter_by(id=event_id).with_for_update().populate_existing().first()
    if not event or not event.test_started_at:
        db.session.rollback()
        return False
    event.test_started_at = None
    event.test_thread_id = None
    _wipe(event_id)
    db.session.commit()
    logging.info(f"[TEST MODE] Ended for {event.name!r}")
    return True


def finish_due_tests():
    """Nothing runs on a schedule here, so whatever reads or scores an event calls this first."""
    now = datetime.now(timezone.utc)
    for event in Event.query.filter(Event.test_started_at.isnot(None)).all():
        if now >= ends_at(event):
            finish(event.id)


def wipe_if_ended(event_id):
    """For a drop that was still being scored while its test ended."""
    event = Event.query.filter_by(id=event_id).populate_existing().first()
    if event and not event.test_started_at and datetime.now(timezone.utc) < event.start_date:
        _wipe(event_id)
        db.session.commit()


def _wipe(event_id):
    """Everything teams earned. The saved actions stay as history, but no longer count for anything."""
    Team.query.filter_by(event_id=event_id, is_test=True).delete(synchronize_session=False)
    team_ids = [row[0] for row in db.session.query(Team.id).filter_by(event_id=event_id)]
    for model in (ChallengeStatus, TaskStatus, TileStatus, BingoPlatinumAward):
        model.query.filter(model.team_id.in_(team_ids)).delete(synchronize_session=False)
    Team.query.filter(Team.id.in_(team_ids)).update({'points': 0}, synchronize_session=False)
