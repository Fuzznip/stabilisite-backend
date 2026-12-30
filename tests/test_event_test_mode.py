"""
Test mode: a bingo scores before its start, and leaves nothing behind.

conftest.py drops the new_stability schema in whatever database DATABASE_URL
points at, so this file refuses to run unless that is a *_test database.
"""
import os
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest

if not os.getenv("DATABASE_URL", "").endswith("_test"):
    pytest.exit("Point DATABASE_URL at a *_test database; conftest drops new_stability.", returncode=1)

from app import app, db
from event_handlers.bingo import bingo
from event_handlers.event_handler import EventSubmission
from helper import dink_server
from models.models import Users
from models.new_events import (
    Action, BingoPlatinum, BingoPlatinumAward, Challenge, ChallengeProof, ChallengeStatus, Event, Task, TaskStatus,
    Team, TeamMember, Tile, TileStatus, Trigger,
)
from services import event_test

NOW = datetime.now(timezone.utc)
START = NOW + timedelta(days=10)
RELEASE = START - timedelta(minutes=15)


@pytest.fixture(scope="module", autouse=True)
def tables():
    with app.app_context():
        db.create_all()
    yield
    with app.app_context():
        db.session.remove()
        db.drop_all()


@pytest.fixture(autouse=True)
def reloads(monkeypatch):
    calls = []
    monkeypatch.setattr("endpoints.v2.event_test.reload_item_list", lambda: calls.append(1) or True)
    return calls


@pytest.fixture
def event():
    """An upcoming bingo: one Whip finishes its only task. Two members and one admin; the first member has a team."""
    with app.app_context():
        event = Event(name="Next bingo", type="bingo", start_date=START, end_date=START + timedelta(days=9),
                      release_date=RELEASE, thread_id="111")
        users = [
            Users(id=uuid.uuid4(), discord_id=str(uuid.uuid4().int)[:18], runescape_name=name, alt_names=[],
                  is_member=member, is_active=True, is_admin=admin, rank="Member")
            for name, member, admin in (("Player", True, False), ("Other", True, False), ("Boss", True, True), ("Guest", False, False))
        ]
        db.session.add_all([event, *users])
        db.session.flush()
        team = Team(event_id=event.id, name="Real Team", points=0)
        tile = Tile(event_id=event.id, name="Tile", index=0)
        whip = Trigger(name="Whip")
        db.session.add_all([team, tile, whip])
        db.session.flush()
        task = Task(tile_id=tile.id, name="Task")
        db.session.add_all([task, TeamMember(team_id=team.id, user_id=users[0].id)])
        db.session.flush()
        db.session.add(Challenge(task_id=task.id, trigger_id=whip.id, quantity=1))
        db.session.commit()
        yield event
        db.session.rollback()
        for model in (Event, Challenge, Trigger, Users):
            model.query.delete()
        db.session.commit()


def submit(rsn="Player"):
    return bingo.bingo_handler(EventSubmission(rsn=rsn, id=None, trigger="Whip", source="Abyssal demon", quantity=1,
                                               totalValue=0, img_path=None, type="DROP"))


def start(event, status=201, **body):
    response = app.test_client().post(f"/v2/events/{event.id}/test", json={"players": "existing", **body})
    assert response.status_code == status, response.get_json()
    return response.get_json()


def end(event, status=200):
    assert app.test_client().delete(f"/v2/events/{event.id}/test").status_code == status


def site_event(event):
    return app.test_client().get(f"/v2/events/{event.id}").get_json(force=True)


def results():
    db.session.expire_all()
    return [m.query.count() for m in (ChallengeStatus, ChallengeProof, TaskStatus, TileStatus, BingoPlatinumAward)]


def test_upcoming_bingo_scores_only_while_tested(event, reloads):
    submit()
    assert results() == [0] * 5

    assert start(event)["dink_reloaded"] is True
    submit()
    team = Team.query.one()
    assert team.points == 3 and results() == [1, 1, 1, 1, 0]
    assert (event.start_date, event.release_date) == (START, RELEASE)

    end(event)
    assert results() == [0] * 5 and Team.query.one().points == 0
    assert TeamMember.query.count() == 1 and Tile.query.count() == Challenge.query.count() == 1
    assert app.test_client().get(f"/v2/events/{event.id}/drops").get_json()["data"] == []
    submit()
    assert results() == [0] * 5
    assert len(reloads) == 2
    end(event, 404)


def test_ending_takes_back_platinums(event):
    root = Challenge(task_id=None, quantity=1)
    db.session.add(root)
    db.session.flush()
    platinum = BingoPlatinum(event_id=event.id, kind="row", line_index=0, name="P", points=30, challenge_id=root.id)
    db.session.add(platinum)
    db.session.commit()
    start(event)
    db.session.add(BingoPlatinumAward(platinum_id=platinum.id, team_id=Team.query.one().id))
    db.session.commit()
    end(event)
    assert results() == [0] * 5 and BingoPlatinum.query.count() == 1


def test_posts_only_go_to_the_test_thread(event):
    start(event, thread_id="222")
    assert {n.threadId for n in submit()} == {"222"}
    end(event)
    start(event)
    assert submit() == []
    assert Team.query.one().points == 3


@pytest.mark.parametrize("players, names", [("clan", {"Player", "Other", "Boss"}), ("admins", {"Boss"})])
def test_random_teams_stand_in_for_the_real_ones(event, players, names):
    real = Team.query.one().id
    start(event, players=players, team_count=len(names))
    teams = site_event(event)["teams"]
    assert str(real) not in [t["id"] for t in teams]
    assert sorted(len(t["members"]) for t in teams) == [1] * len(names)
    assert {m for t in teams for m in t["members"]} == names

    submit("Boss")
    assert db.session.get(Team, real).points == 0
    assert sorted(t["points"] for t in site_event(event)["teams"])[-1] == 3

    end(event)
    assert [t["id"] for t in site_event(event)["teams"]] == [str(real)]
    assert results() == [0] * 5


def test_ends_by_itself_when_the_board_opens(event):
    start(event, players="clan", team_count=2)
    submit()
    event.release_date = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.session.commit()

    data = site_event(event)
    assert data["test_started_at"] is None and [t["name"] for t in data["teams"]] == ["Real Team"]
    assert results() == [0] * 5
    start(event, 409)


def test_real_results_survive_the_real_start(event):
    start(event)
    submit()
    event.release_date = event.start_date = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.session.commit()
    submit()
    assert Team.query.one().points == 3 and results() == [1, 1, 1, 1, 0]
    site_event(event)
    assert Team.query.one().points == 3
    end(event, 404)


def test_a_drop_still_scoring_when_the_test_ends_is_wiped(event, monkeypatch):
    start(event)
    event_id, scoring, ending = event.id, threading.Event(), threading.Event()
    db.session.commit()
    original = bingo.process_submission_for_team

    def slow(*args):
        scoring.set()
        ending.wait(5)
        time.sleep(0.5)  # finish() is now waiting for this drop
        return original(*args)
    monkeypatch.setattr(bingo, "process_submission_for_team", slow)

    def in_app(work):
        with app.app_context():
            work()
    drop = threading.Thread(target=in_app, args=(submit,))
    drop.start()
    assert scoring.wait(5)
    end_it = threading.Thread(target=in_app, args=(lambda: event_test.finish(event_id),))
    end_it.start()
    ending.set()
    drop.join(10)
    end_it.join(10)
    assert Action.query.count() >= 1
    assert results() == [0] * 5 and Team.query.one().points == 0


def test_refuses_what_could_harm_a_real_event(event):
    Team.query.one().points = 5
    db.session.commit()
    start(event, 409)
    Team.query.one().points = 0
    running = Event(name="Running", type="bingo", start_date=NOW - timedelta(days=1), end_date=NOW + timedelta(days=1))
    db.session.add(running)
    db.session.commit()
    start(event, 409)
    start(running, 409)
    db.session.delete(running)
    db.session.commit()
    start(event)
    start(event, 409)


def test_rejects_bad_input(event):
    start(event, 400, players="everyone")
    start(event, 400, players="clan", team_count=9)
    start(event, 400, players="clan", team_count=True)
    start(event, 400, thread_id="https://discord.com")
    start(event, 409, players="admins", team_count=2)
    assert Team.query.filter_by(is_test=True).count() == 0


def test_item_list_includes_a_tested_event(event):
    whitelist = lambda: app.test_client().get("/events/whitelist")
    assert whitelist().status_code == 404
    start(event)
    assert whitelist().get_json(force=True)["triggers"] == ["Whip"]


def test_item_list_reload_reports_failure(monkeypatch):
    class Response:
        def __init__(self, body): self.body = body
        def raise_for_status(self): pass
        def json(self): return self.body
    monkeypatch.delenv("DINK_SERVER_URL", raising=False)
    assert dink_server.reload_item_list() is False
    monkeypatch.setenv("DINK_SERVER_URL", "http://dink.test")
    for body, expected in (({"message": "ok"}, True), ({"error": "no"}, False)):
        monkeypatch.setattr(dink_server.requests, "post", lambda *a, **k: Response(body))
        assert dink_server.reload_item_list() is expected
