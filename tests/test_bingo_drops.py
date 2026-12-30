"""
The bingo drop feed, and the Wise Old Man XP feed.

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
from helper import wise_old_man
from models.models import Users
from models.new_events import Action, Challenge, ChallengeStatus, Event, Task, Team, TeamMember, Tile, Trigger
from services import bingo_xp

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
    """A running bingo where "Whip" counts for two tasks and mining XP for one."""
    with app.app_context():
        event = Event(name="Drops test", type="bingo", start_date=NOW - timedelta(hours=1), end_date=NOW + timedelta(days=1))
        users = [
            Users(id=uuid.uuid4(), discord_id=str(uuid.uuid4().int)[:18], runescape_name=name, alt_names=[],
                  is_member=True, is_active=True, rank="Member")
            for name in ("Player", "Bystander")
        ]
        db.session.add_all([event, *users])
        db.session.flush()
        team = Team(event_id=event.id, name="Team A", points=0)
        tile = Tile(event_id=event.id, name="Tile", index=0)
        whip, mining = Trigger(name="Whip"), Trigger(name="Mining", type="SKILL")
        db.session.add_all([team, tile, whip, mining])
        db.session.flush()
        db.session.add(TeamMember(team_id=team.id, user_id=users[0].id))
        for trigger, quantity in ((whip, 50), (whip, 60), (mining, 1000)):
            task = Task(tile_id=tile.id, name="Task")
            db.session.add(task)
            db.session.flush()
            db.session.add(Challenge(task_id=task.id, trigger_id=trigger.id, quantity=quantity))
        db.session.commit()
        yield event, team, mining
        db.session.rollback()
        Event.query.delete()
        Challenge.query.delete()
        Trigger.query.delete()
        Users.query.delete()
        db.session.commit()


def submit(trigger, rsn="Player", type="DROP", img_path=None):
    bingo_handler(EventSubmission(rsn=rsn, id=None, trigger=trigger, source="Abyssal demon", quantity=1,
                                  totalValue=0, img_path=img_path, type=type))


def drops(event, status=200, **params):
    response = app.test_client().get(f"/v2/events/{event.id}/drops", query_string=params)
    assert response.status_code == status
    return response.get_json().get("data")


def test_only_drops_that_counted_are_listed_once(bingo):
    event, team, _ = bingo
    submit("Whip", img_path="https://bucket/whip.png")
    submit("Whip", rsn="Bystander")
    submit("Bones")

    [drop] = drops(event)
    assert (drop["player"], drop["team_id"], drop["name"]) == ("Player", str(team.id), "Whip")
    assert drop["img_path"] == "https://bucket/whip.png"


def test_newest_first_filtered_and_paged(bingo):
    event, _, _ = bingo
    for _ in range(3):
        submit("Whip")
    submit("Whip", type="LOOT")

    everything = drops(event)
    assert [d["type"] for d in everything] == ["LOOT", "DROP", "DROP", "DROP"]
    assert drops(event, type="DROP,PET") == everything[1:]
    first = drops(event, limit=3)
    assert first + drops(event, limit=3, before=first[-1]["id"]) == everything


def test_paging_keeps_drops_with_the_same_date(bingo):
    event, _, _ = bingo
    for _ in range(4):
        submit("Whip")
    Action.query.update({"date": NOW})
    db.session.commit()

    first = drops(event, limit=2)
    second = drops(event, limit=2, before=first[-1]["id"])
    assert len({d["id"] for d in first + second}) == 4


def test_bad_requests(bingo):
    event, _, _ = bingo
    drops(event, status=400, before="nope")
    drops(event, status=400, before=str(uuid.uuid4()))
    assert app.test_client().get("/v2/events/nope/drops").status_code == 404
    assert app.test_client().get(f"/v2/events/{uuid.uuid4()}/drops").status_code == 404


@pytest.fixture
def wom(monkeypatch):
    """Sets what Wise Old Man reports for mining."""
    gains = {}
    monkeypatch.setenv("WOM_COMPETITION_ID", "77")
    monkeypatch.setattr(wise_old_man, "request_competition_update", lambda *args: None)
    monkeypatch.setattr(wise_old_man, "fetch_competition_gains", lambda competition, metric: [
        {"player_id": 5, "rsn": rsn, "gained": gained} for rsn, gained in gains.items()
    ] if metric == "mining" else [])
    return gains


def mining_xp(team, trigger):
    db.session.expire_all()
    challenge = Challenge.query.filter_by(trigger_id=trigger.id).one()
    status = ChallengeStatus.query.filter_by(team_id=team.id, challenge_id=challenge.id).first()
    return status.quantity if status else 0


def test_each_poll_adds_only_new_xp(bingo, wom):
    _, team, mining = bingo
    wom["Player"] = 400
    assert bingo_xp.poll_competition() == 1
    assert bingo_xp.poll_competition() == 0
    wom["Player"] = 700
    assert bingo_xp.poll_competition() == 1
    assert mining_xp(team, mining) == 700


def test_a_renamed_player_keeps_their_total(bingo, wom):
    _, team, mining = bingo
    wom["Player"] = 400
    bingo_xp.poll_competition()
    Users.query.filter_by(runescape_name="Player").update({"runescape_name": "Renamed"})
    db.session.commit()
    del wom["Player"]
    wom["Renamed"] = 500
    bingo_xp.poll_competition()
    assert mining_xp(team, mining) == 500


def test_nothing_is_fetched_without_a_competition_or_running_bingo(bingo, wom, monkeypatch):
    event, _, _ = bingo
    monkeypatch.setattr(wise_old_man, "fetch_competition_gains", lambda *args: pytest.fail("fetched"))
    event.start_date = NOW + timedelta(hours=1)
    db.session.commit()
    assert bingo_xp.poll_competition() == 0
    monkeypatch.delenv("WOM_COMPETITION_ID")
    event.start_date = NOW - timedelta(hours=1)
    db.session.commit()
    assert bingo_xp.poll_competition() == 0
