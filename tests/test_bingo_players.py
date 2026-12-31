"""
Each player's share of their bingo team's task points.

conftest.py drops the new_stability schema in whatever database DATABASE_URL
points at, so this file refuses to run unless that is a *_test database.
"""
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest

if not os.getenv("DATABASE_URL", "").endswith("_test"):
    pytest.exit("Point DATABASE_URL at a *_test database; conftest drops new_stability.", returncode=1)

from app import app, db
from event_handlers.bingo.bingo import bingo_handler
from event_handlers.event_handler import EventSubmission
from models.models import Users
from models.new_events import Challenge, Event, Task, Team, TeamMember, Tile, Trigger

NOW = datetime.now(timezone.utc)


@pytest.fixture(scope="module", autouse=True)
def tables():
    with app.app_context():
        db.create_all()
    yield
    with app.app_context():
        db.session.remove()
        db.drop_all()


@pytest.fixture
def bingo():
    """Two players on a team, and add_task(tree) to give its one tile a task."""
    with app.app_context():
        event = Event(name="Players test", type="bingo", start_date=NOW - timedelta(hours=1), end_date=NOW + timedelta(days=1))
        users = [
            Users(id=uuid.uuid4(), discord_id=str(uuid.uuid4().int)[:18], runescape_name=name, alt_names=[],
                  is_member=True, is_active=True, rank="Member")
            for name in ("Ann", "Bob")
        ]
        db.session.add_all([event, *users])
        db.session.flush()
        teams = [Team(event_id=event.id, name=name, points=0) for name in ("Team A", "Team B")]
        tile = Tile(event_id=event.id, name="Tile", index=0)
        db.session.add_all([*teams, tile])
        db.session.flush()
        db.session.add_all([TeamMember(team_id=teams[0].id, user_id=u.id) for u in users])
        db.session.commit()

        def add_challenge(task, node, parent=None):
            quantity, content, *value = node
            challenge = Challenge(task_id=task.id, parent_challenge_id=parent, value=value[0] if value else 1,
                                  quantity=db.null() if quantity is None else quantity)
            if isinstance(content, str):
                trigger = Trigger(name=content)
                db.session.add(trigger)
                db.session.flush()
                challenge.trigger_id = trigger.id
            db.session.add(challenge)
            db.session.flush()
            for child in content if isinstance(content, list) else []:
                add_challenge(task, child, challenge.id)

        def add_task(*trees, require_all=False):
            task = Task(tile_id=tile.id, name="Task", require_all=require_all)
            db.session.add(task)
            db.session.flush()
            for tree in trees:
                add_challenge(task, tree)
            db.session.commit()

        yield event, teams, add_task
        db.session.rollback()
        Event.query.delete()
        Challenge.query.delete()
        Trigger.query.delete()
        Users.query.delete()
        db.session.commit()


def submit(rsn, trigger, quantity=1, type="DROP"):
    bingo_handler(EventSubmission(rsn=rsn, id=None, trigger=trigger, source="Boss", quantity=quantity,
                                  totalValue=0, img_path=None, type=type))


def players(event):
    response = app.test_client().get(f"/v2/events/{event.id}/bingo-players")
    assert response.status_code == 200
    return response.get_json()["data"]


def points(event):
    return {p["player"]: p["points"] for p in players(event)}


def test_a_shared_goal_is_split_and_extra_kills_earn_nothing(bingo):
    event, _, add_task = bingo
    add_task((100, [(None, "Zulrah")]))
    submit("Ann", "Zulrah", 25)
    assert points(event) == {"Ann": 0}
    submit("Bob", "Zulrah", 100)
    submit("Ann", "Zulrah", 500)
    assert points(event) == {"Bob": 2.2, "Ann": 0.8}


def test_any_one_of_credits_only_the_goal_that_finished_it(bingo):
    event, _, add_task = bingo
    add_task((1, [(5, "Shard"), (1, "Pet")]))
    submit("Ann", "Shard", 4)
    submit("Bob", "Pet")
    submit("Ann", "Shard", 1)
    assert points(event) == {"Bob": 3, "Ann": 0}


def test_items_worth_more_and_nested_sets(bingo):
    event, _, add_task = bingo
    add_task((4, [(None, "Common", 1), (None, "Rare", 3)]))
    add_task((2, [(1, [(1, "Helm A"), (1, "Ring")]), (1, "Helm B")]))
    submit("Ann", "Common")
    submit("Bob", "Rare")
    submit("Ann", "Helm A")
    submit("Bob", "Helm B")
    assert points(event) == {"Bob": 3.8, "Ann": 2.2}


def test_every_goal_of_an_all_task_counts_equally(bingo):
    event, _, add_task = bingo
    add_task((1, "Sword"), (10, "Shield"), require_all=True)
    submit("Ann", "Sword")
    assert points(event) == {"Ann": 0}
    submit("Bob", "Shield", 10)
    assert points(event) == {"Ann": 1.5, "Bob": 1.5}


def test_items_are_rolled_up_and_counted_once(bingo):
    event, [team, _], add_task = bingo
    add_task((50, "Zulrah"))
    add_task((100, "Zulrah"))
    submit("Ann", "Zulrah", 2, type="KC")
    submit("Ann", "Zulrah", 3, type="KC")
    [ann] = players(event)
    assert ann["team_id"] == str(team.id)
    [item] = ann["items"]
    assert (item["name"], item["type"], item["quantity"], item["counts_for"]) == ("Zulrah", "KC", 5, ["Tile"])


def test_drops_can_be_filtered_by_team(bingo):
    event, teams, add_task = bingo
    add_task((5, "Whip"))
    submit("Ann", "Whip")

    def drops(team_id):
        return app.test_client().get(f"/v2/events/{event.id}/drops", query_string={"team_id": team_id})

    assert [len(drops(team.id).get_json()["data"]) for team in teams] == [1, 0]
    assert drops("nope").status_code == 400


def test_unknown_event(bingo):
    assert app.test_client().get("/v2/events/nope/bingo-players").status_code == 404
    assert app.test_client().get(f"/v2/events/{uuid.uuid4()}/bingo-players").status_code == 404
