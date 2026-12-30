"""
Bingo platinums (unlock, progress, award, endpoints) and line bonuses.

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
from event_handlers.bingo.bingo import bingo_handler, count_lines
from event_handlers.event_handler import EventSubmission
from models.models import Users
from models.new_events import (
    BingoPlatinum, BingoPlatinumAward, Challenge, Event, Task, Team, TeamMember, Tile, Trigger,
)
from services.triggers import triggers_for_events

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
def board():
    """A running bingo: tile N's task M needs one "tN-M" drop."""
    with app.app_context():
        event = Event(name="Platinum test", type="bingo", start_date=NOW - timedelta(hours=1), end_date=NOW + timedelta(days=1))
        user = Users(id=uuid.uuid4(), discord_id=str(uuid.uuid4().int)[:18], runescape_name="Tester", alt_names=[],
                     is_member=True, is_active=True, rank="Member")
        db.session.add_all([event, user])
        db.session.flush()
        team = Team(event_id=event.id, name="Team A", points=0)
        rival = Team(event_id=event.id, name="Team B", points=0)
        db.session.add_all([team, rival])
        db.session.flush()
        db.session.add(TeamMember(team_id=team.id, user_id=user.id))
        for i in range(25):
            tile = Tile(event_id=event.id, name=f"Tile {i}", index=i)
            db.session.add(tile)
            db.session.flush()
            for m in range(3):
                task = Task(tile_id=tile.id, name=f"Task {m}")
                trigger = Trigger(name=f"t{i}-{m}")
                db.session.add_all([task, trigger])
                db.session.flush()
                db.session.add(Challenge(task_id=task.id, trigger_id=trigger.id, quantity=1))
        db.session.commit()
        yield event, team, rival
        db.session.rollback()
        Event.query.delete()
        Challenge.query.delete()
        Trigger.query.delete()
        Users.query.delete()
        db.session.commit()


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("API_KEY", "test-key")
    c = app.test_client()
    c.environ_base["HTTP_X_API_KEY"] = "test-key"
    return c


def drop(name, quantity=1, source=None, type="DROP"):
    return bingo_handler(EventSubmission(
        rsn="Tester", id=None, trigger=name, source=source, quantity=quantity, totalValue=0,
        img_path=None, type=type, request_id=str(uuid.uuid4())))


def leaf(name, quantity=1, **trigger):
    return {"quantity": quantity, "trigger": {"name": name, **trigger}}


def add(client, event, kind="row", line_index=0, points=30, challenge=None):
    return client.post(f"/v2/events/{event.id}/platinums", json={
        "kind": kind, "line_index": line_index, "name": f"{kind} {line_index}", "points": points,
        "challenge": challenge or leaf("Prize")})


def overview(client, event):
    return client.get(f"/v2/events/{event.id}/platinums").get_json()["data"]


def silver(tiles):
    for i in tiles:
        drop(f"t{i}-0")
        drop(f"t{i}-1")


def titles(notifications):
    return [n.title for n in notifications]


def points(team):
    db.session.refresh(team)
    return team.points


# ── Line bonuses ──────────────────────────────────────────────────────────────

def test_count_lines_counts_every_level_of_each_line():
    grid = [[0] * 5 for _ in range(5)]
    grid[2] = [2, 3, 2, 3, 2]
    assert count_lines(grid) == 2
    assert count_lines([[3] * 5 for _ in range(5)]) == 30


def test_one_drop_on_two_tiles_of_a_line_pays_the_line_once(board):
    event, team, _ = board
    shared = Trigger.query.filter_by(name="t3-0").one()
    other = Trigger.query.filter_by(name="t4-0").one()
    Challenge.query.filter_by(trigger_id=other.id).update({"trigger_id": shared.id})
    db.session.commit()
    for i in range(3):
        drop(f"t{i}-0")
    assert "Bingo!" in titles(drop("t3-0"))
    assert points(team) == 5 * 3 + 15


def test_one_drop_finishing_two_tasks_on_a_tile_pays_both_levels(board):
    event, team, _ = board
    shared = Trigger.query.filter_by(name="t4-0").one()
    other = Trigger.query.filter_by(name="t4-1").one()
    Challenge.query.filter_by(trigger_id=other.id).update({"trigger_id": shared.id})
    db.session.commit()
    silver(range(4))
    drop("t4-0")
    assert points(team) == 10 * 3 + 2 * 15


# ── Platinums ─────────────────────────────────────────────────────────────────

def test_progress_before_unlock_counts_and_pays_when_the_line_goes_silver(board, client):
    event, team, rival = board
    assert add(client, event).status_code == 201
    assert titles(drop("Prize")) == []

    before = overview(client, event)[0]["teams"][str(team.id)]
    assert (before["unlocked"], before["awarded"], before["silver_tiles"]) == (False, False, 0)
    assert list(before["progress"].values()) == [{"quantity": 1, "completed": True}]

    silver(range(4))
    drop("t4-0")
    assert BingoPlatinumAward.query.count() == 0      # bronze line is not enough
    assert "Platinum Complete!" in titles(drop("t4-1"))
    assert points(team) == 10 * 3 + 2 * 15 + 30

    teams = overview(client, event)[0]["teams"]
    assert teams[str(team.id)]["unlocked"] and teams[str(team.id)]["awarded"]
    assert not teams[str(rival.id)]["unlocked"] and teams[str(rival.id)]["progress"] == {}


def test_unlock_then_complete_pays_exactly_once(board, client):
    event, team, _ = board
    add(client, event, kind="column", line_index=1)
    column = [1, 6, 11, 16, 21]
    silver(column[:4])
    drop("t21-0")
    assert "Platinum Unlocked!" in titles(drop("t21-1"))
    base = points(team)
    assert titles(drop("Prize")) == ["Platinum Complete!"]
    assert titles(drop("Prize")) == []
    drop("t0-0")
    assert points(team) == base + 30 + 3


def test_groups_repeatables_and_sources(board, client):
    event, team, _ = board
    add(client, event, challenge={"quantity": 3, "children": [
        leaf("Kit"),
        {"quantity": 1, "children": [leaf("Red dust"), leaf("Blue dust")]},
        {"quantity": 5, "children": [leaf("Boss", None, type="KC"), leaf("Hard boss", None, type="KC")]},
    ]})
    add(client, event, line_index=1, challenge=leaf("Mace", source="Right boss"))
    root = BingoPlatinum.query.filter_by(line_index=0).one().challenge_id

    def state(index=0):
        return overview(client, event)[index]["teams"][str(team.id)]["progress"]

    drop("Red dust"); drop("Blue dust")               # one dust slot, however many dusts
    drop("Kit"); drop("Kit")
    for _ in range(4):
        drop("Boss", type="KC")
    assert state()[str(root)] == {"quantity": 2, "completed": False}
    drop("Hard boss", type="KC")
    assert state()[str(root)] == {"quantity": 3, "completed": True}

    drop("Mace", source="Wrong boss")
    assert state(1) == {}
    drop("Mace", source="Right boss")
    assert len(state(1)) == 1


def test_blackout_needs_the_whole_board_silver(board, client):
    event, team, _ = board
    add(client, event, kind="board", points=100)
    drop("Prize")
    silver(range(24))
    drop("t24-0")
    assert BingoPlatinumAward.query.count() == 0
    drop("t24-1")
    assert BingoPlatinumAward.query.count() == 1
    assert points(team) == 50 * 3 + 20 * 15 + 100


def test_whitelist_includes_nested_platinum_triggers(board, client):
    event, _, _ = board
    add(client, event, challenge={"quantity": 1, "children": [{"quantity": 1, "children": [leaf("Deep item")]}]})
    assert "Deep item" in {t.name for t in triggers_for_events([event.id])}


# ── Endpoints ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("change", [
    {"kind": "diagonal"}, {"line_index": 5}, {"kind": "board", "line_index": 1}, {"name": ""},
    {"points": -1}, {"points": "30"}, {"challenge": None}, {"challenge": {"quantity": 1}},
    {"challenge": leaf("Prize", None)}, {"challenge": leaf("Prize", 0)},
    {"challenge": {"quantity": 1, "children": [{"quantity": None, "children": [leaf("Prize")]}]}},
])
def test_bad_platinums_are_rejected(board, client, change):
    event, _, _ = board
    body = {"kind": "row", "line_index": 0, "name": "Row", "points": 30, "challenge": leaf("Prize"), **change}
    assert client.post(f"/v2/events/{event.id}/platinums", json=body).status_code == 400
    assert BingoPlatinum.query.count() == 0


def test_a_line_takes_one_platinum(board, client):
    event, _, _ = board
    assert add(client, event).status_code == 201
    assert add(client, event).status_code == 409
    assert add(client, event, kind="column").status_code == 201


def test_edit_and_delete(board, client):
    event, _, _ = board
    id = add(client, event, challenge={"quantity": 1, "children": [leaf("Prize")]}).get_json()["id"]
    drop("Prize")
    assert client.put(f"/v2/platinums/{id}", json={"points": 45}).status_code == 200
    assert overview(client, event)[0]["points"] == 45
    assert client.put(f"/v2/platinums/{id}", json={"kind": "board"}).status_code == 400
    assert client.delete(f"/v2/platinums/{id}").status_code == 200
    assert overview(client, event) == []
    assert Challenge.query.filter_by(task_id=None).count() == 0
