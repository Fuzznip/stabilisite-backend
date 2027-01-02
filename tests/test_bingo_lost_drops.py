"""
Drops that used to go missing or count twice: shared with another event, landing together, or reported twice.

conftest.py drops the new_stability schema in whatever database DATABASE_URL
points at, so this file refuses to run unless that is a *_test database.
"""
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

if not os.getenv("DATABASE_URL", "").endswith("_test"):
    pytest.exit("Point DATABASE_URL at a *_test database; conftest drops new_stability.", returncode=1)

from app import app, db
from event_handlers.bingo import bingo
from event_handlers.event_handler import EventHandler, EventSubmission
from models.models import Users
from models.new_events import (
    Action, BotwBoss, Challenge, ChallengeProof, ChallengeStatus, Event, Region, Task, TaskStatus, Team, TeamMember, Territory, Tile, Trigger,
)

NOW = datetime.now(timezone.utc)
DATES = {"start_date": NOW - timedelta(hours=1), "end_date": NOW + timedelta(days=1)}
ITEMS = [f"Item {n}" for n in range(8)]


@pytest.fixture(scope="module", autouse=True)
def tables():
    with app.app_context():
        db.create_all()
    yield
    with app.app_context():
        db.session.remove()
        db.drop_all()


def add(row):
    db.session.add(row)
    db.session.flush()
    return row


@pytest.fixture
def team():
    """A running bingo with one task: 40 in total from eight items."""
    with app.app_context():
        event = add(Event(name="Bingo", type="bingo", **DATES))
        user = add(Users(id=uuid.uuid4(), discord_id="1", runescape_name="Player", alt_names=[], is_member=True,
                         is_active=True, rank="Member"))
        team = add(Team(event_id=event.id, name="Team", points=0))
        add(TeamMember(team_id=team.id, user_id=user.id))
        tile = add(Tile(event_id=event.id, name="Tile", index=0))
        task = add(Task(tile_id=tile.id, name="Task"))
        root = add(Challenge(task_id=task.id, quantity=40))
        for name in ITEMS:
            trigger = add(Trigger(name=name))
            add(Challenge(task_id=task.id, parent_challenge_id=root.id, trigger_id=trigger.id, quantity=db.null()))
        db.session.commit()
        yield team
        db.session.rollback()
        for model in (Event, Challenge, Trigger, Action, Users):
            model.query.delete()
        db.session.commit()


def submission(item, request_id=None, rsn="Player", type="LOOT"):
    return EventSubmission(rsn=rsn, id=None, trigger=item, source="PET" if type == "PET" else "Boss", quantity=1,
                           totalValue=0, img_path=None, type=type, request_id=request_id or str(uuid.uuid4()))


def progress(team):
    db.session.expire_all()
    return (ChallengeStatus.query.join(Challenge).filter(
        ChallengeStatus.team_id == team.id, Challenge.trigger_id.is_(None)).one().quantity)


def test_a_drop_counts_for_bingo_while_boss_of_the_week_runs(team):
    botw = add(Event(name="Botw", type="botw", **DATES))
    root = add(Challenge(quantity=1))
    add(BotwBoss(event_id=botw.id, name="Boss", challenge_id=root.id))
    add(Challenge(parent_challenge_id=root.id, trigger_id=Trigger.query.filter_by(name="Item 0").one().id, quantity=1))
    db.session.commit()

    for item in ("Item 0", "Item 1"):  # the boss scores only the first
        EventHandler.handle_event(submission(item))
    assert progress(team) == 2
    assert Action.query.count() == 2


def test_a_drop_counts_for_conquest_while_bingo_runs(team):
    conquest = add(Event(name="Conquest", type="conquest", **DATES))
    other = add(Team(event_id=conquest.id, name="Conquerors", points=0))
    add(TeamMember(team_id=other.id, user_id=Users.query.one().id))
    challenge = add(Challenge(trigger_id=Trigger.query.filter_by(name="Item 0").one().id, quantity=1))
    region = add(Region(event_id=conquest.id, name="Region"))
    add(Territory(region_id=region.id, name="Land", challenge_id=challenge.id))
    db.session.commit()

    EventHandler.handle_event(submission("Item 0", "same"))
    EventHandler.handle_event(submission("Item 0", "same"))
    assert progress(team) == 1
    assert ChallengeStatus.query.filter_by(team_id=other.id).one().quantity == 1


def test_a_resent_drop_counts_once(team):
    for _ in range(2):
        bingo.bingo_handler(submission("Item 0", "same"))
    assert progress(team) == 1


def test_drops_landing_together_all_count(team):
    db.session.commit()

    def send(n):
        with app.app_context():
            return bingo.bingo_handler(submission(ITEMS[n % len(ITEMS)]))
    with ThreadPoolExecutor(8) as pool:
        posts = [p for posts in pool.map(send, range(40)) for p in posts]

    assert progress(team) == 40
    assert TaskStatus.query.one().completed and len(posts) == 1
    assert db.session.get(Team, team.id).points == 3


def test_a_drop_that_fails_halfway_can_be_sent_again(team, monkeypatch):
    def fail(*args):
        raise RuntimeError
    with monkeypatch.context() as patch:
        patch.setattr(bingo.platinum_service, "award_completed", fail)
        EventHandler.handle_event(submission("Item 0", "retry"))
    assert ChallengeStatus.query.count() == 0
    EventHandler.handle_event(submission("Item 0", "retry"))
    assert progress(team) == 1


@pytest.mark.parametrize("types", [("LOOT", "PET"), ("PET", "LOOT")])
def test_a_pet_reported_as_loot_and_as_a_pet_counts_once(team, types):
    for type in types:
        bingo.bingo_handler(submission("Item 0", type=type))
    assert progress(team) == 1
    assert ChallengeProof.query.count() == 1


def test_both_reports_of_a_pet_landing_together_count_once(team):
    db.session.commit()

    def send(type):
        with app.app_context():
            bingo.bingo_handler(submission("Item 0", type=type))
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(send, ("LOOT", "PET")))
    assert progress(team) == 1


def test_a_pet_still_counts_on_a_boss_only_challenge_when_its_loot_comes_second(team):
    Trigger.query.filter_by(name="Item 0").one().source = "Boss"
    db.session.commit()
    for type in ("PET", "LOOT"):
        bingo.bingo_handler(submission("Item 0", type=type))
    assert progress(team) == 1


def test_separate_pets_all_count(team):
    other = add(Users(id=uuid.uuid4(), discord_id="2", runescape_name="Other", alt_names=[], is_member=True,
                      is_active=True, rank="Member"))
    add(TeamMember(team_id=team.id, user_id=other.id))
    db.session.commit()

    bingo.bingo_handler(submission("Item 0", type="PET"))
    bingo.bingo_handler(submission("Item 0", type="LOOT", rsn="Other"))  # another player's
    bingo.bingo_handler(submission("Item 1", type="LOOT"))  # a different pet
    Action.query.update({Action.date: Action.date - timedelta(hours=1)})
    db.session.commit()
    bingo.bingo_handler(submission("Item 0", type="LOOT"))  # the same pet again, later
    assert progress(team) == 4


def test_the_same_loot_twice_in_a_row_counts_twice(team):
    for _ in range(2):
        bingo.bingo_handler(submission("Item 0"))
    assert progress(team) == 2
