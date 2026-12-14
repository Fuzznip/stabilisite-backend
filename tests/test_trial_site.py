"""Website endpoints for the trial board: who sees and may do what.

conftest.py drops the new_stability schema in whatever database DATABASE_URL
points at, so this file refuses to run unless that is a *_test database.
"""
import os

import pytest
import sqlalchemy as sa

if not os.getenv("DATABASE_URL", "").endswith("_test"):
    pytest.exit("Point DATABASE_URL at a *_test database; conftest drops new_stability.", returncode=1)

from app import app, db
from models.models import Users
from models.trial_board import state
from services.trial_board import TrialBoard

STAFF, BOARD, OTHER_BOARD, TRIALIST, STRANGER = (str(710000000000000001 + i) for i in range(5))
EVERYONE = (STAFF, BOARD, OTHER_BOARD, TRIALIST, STRANGER)

SETTINGS = {
    "TRIAL_BOARD_ENABLED": "true",
    "TRIAL_BOARD_GUILD_ID": "1",
    "TRIAL_BOARD_QUEUE_CHANNEL_ID": "100",
    "TRIAL_BOARD_STAFF_CHANNEL_ID": "200",
    "TRIAL_BOARD_STAFF_ROLE_IDS": "300",
    "TRIAL_BOARD_VOLUNTEER_ROLE_IDS": "400",
}


@pytest.fixture(scope="module", autouse=True)
def tables():
    with app.app_context():
        db.create_all()
    yield
    with app.app_context():
        db.session.remove()
        db.drop_all()


@pytest.fixture(autouse=True)
def board(monkeypatch):
    """A running board with one open trial that BOARD has already picked up."""
    for name, value in SETTINGS.items():
        monkeypatch.setenv(name, value)
    with app.app_context():
        with db.engine.begin() as c:
            c.execute(state.insert().values(id=1, paused=False))
        for ident in EVERYONE:
            db.session.add(Users(discord_id=ident, runescape_name=f"Player {ident[-1]}", rank="Trialist",
                                 is_admin=ident == STAFF, is_member=True, is_active=True))
        db.session.commit()
        service = TrialBoard(db.engine)
        service.sync_roles([int(BOARD), int(OTHER_BOARD)])
        trial = service.create(int(TRIALIST), 900, 14, int(STAFF))
        service.join(trial["id"], int(BOARD))
    yield trial["id"]
    with app.app_context():
        db.session.remove()
        with db.engine.begin() as c:
            c.execute(sa.text(
                "TRUNCATE new_stability.trial_board_state, new_stability.trial_board_jobs, "
                "new_stability.trial_board_requests, new_stability.trial_board_audit, "
                "new_stability.trial_board_feedback, new_stability.trial_board_assignments, "
                "new_stability.trial_board_volunteers, new_stability.trial_board_trials "
                "RESTART IDENTITY CASCADE"))
        Users.query.filter(Users.discord_id.in_(EVERYONE)).delete()
        db.session.commit()


@pytest.fixture
def client():
    return app.test_client()


def act(client, user, action, **data):
    return client.post("/trial-board/site/actions", json={"user_id": user, "action": action, "data": data})


def overview(client, user):
    response = client.get(f"/trial-board/site/overview?user_id={user}")
    assert response.status_code == 200, response.json
    return response.json


def test_each_person_sees_their_own_part(client, board):
    staff, member, trialist, stranger = (overview(client, u) for u in (STAFF, BOARD, TRIALIST, STRANGER))

    assert (staff["is_staff"], staff["is_volunteer"]) == (True, False)
    assert staff["staff"]["members"] == [BOARD, OTHER_BOARD]
    assert [t["id"] for t in staff["queue"]] == [board]

    assert (member["is_staff"], member["is_volunteer"], member["staff"]) == (False, True, None)
    assert member["queue"][0]["volunteers"] == [BOARD]          # IDs are strings for JavaScript
    assert member["people"][TRIALIST]["name"] == "Player 4"

    assert trialist["queue"] == [] and trialist["staff"] is None
    assert stranger["queue"] == [] and stranger["staff"] is None


def test_profile_summary_shows_a_member_their_own_trial(client, board):
    def me(user):
        response = client.get(f"/trial-board/site/me?user_id={user}")
        assert response.status_code == 200, response.json
        return response.json

    mine = me(TRIALIST)
    assert (mine["is_staff"], mine["is_volunteer"]) == (False, False)
    assert mine["trial"]["id"] == board
    assert mine["trial"]["volunteers"] == [BOARD]
    assert mine["people"][BOARD]["name"] == "Player 2"      # so the page can name their volunteers
    assert mine["trial_days"] == 14

    assert me(BOARD)["is_volunteer"] is True and me(BOARD)["trial"] is None
    assert me(STAFF)["is_staff"] is True
    assert me(STRANGER) == dict(me(STRANGER), is_staff=False, is_volunteer=False, trial=None, people={})

    act(client, STAFF, "close", number=board, outcome="accepted")
    assert me(TRIALIST)["trial"] is None                     # finished trials drop off the profile


def test_board_member_volunteers_vouches_and_staff_closes(client, board):
    assert act(client, OTHER_BOARD, "join", number=board).json["result"]["volunteers"] == [BOARD, OTHER_BOARD]
    assert act(client, OTHER_BOARD, "leave", number=board).json["result"]["volunteers"] == [BOARD]
    vouched = act(client, BOARD, "vouch", number=board, recommendation="recommend", notes="Good comms all night.")
    assert vouched.json["result"]["vouches"] == [BOARD]
    assert act(client, BOARD, "close", number=board, outcome="accepted").status_code == 409   # staff only
    closed = act(client, STAFF, "close", number=board, outcome="accepted").json["result"]
    assert (closed["status"], closed["outcome"]) == ("closed", "accepted")


def test_vouch_notes_reach_staff_and_their_author_only(client, board):
    act(client, BOARD, "vouch", number=board, recommendation="concern", notes="Left mid-raid without a word.")

    def detail(user):
        return client.get(f"/trial-board/site/trials/{board}?user_id={user}")

    assert detail(STAFF).json["vouches"][0]["notes"] == "Left mid-raid without a word."
    own = detail(BOARD).json["vouches"]                         # a member can read back what they wrote
    assert [(v["author"], v["notes"]) for v in own] == [(BOARD, "Left mid-raid without a word.")]
    for user in (OTHER_BOARD, TRIALIST):
        body = detail(user)
        assert body.status_code == 200
        assert body.json["vouches"] == []
        assert "Left mid-raid" not in body.get_data(as_text=True)
        assert body.json["trial"]["vouches"] == [BOARD]        # who vouched is visible, not what they said
    assert detail(STRANGER).status_code == 409


def test_only_board_members_act_and_only_listed_actions_exist(client, board):
    for user in (TRIALIST, STRANGER, STAFF):
        assert act(client, user, "join", number=board).status_code == 409
        assert act(client, user, "vouch", number=board, recommendation="recommend", notes="Pretend vouch.").status_code == 409
    assert act(client, STRANGER, "pause").status_code == 409
    for action in ("roles", "role", "activity", "dispatch", "ack", "create", "problem", "suspend"):
        assert act(client, STAFF, action, users=[1], channel=900).status_code == 400
    assert act(client, None, "join", number=board).status_code == 409
    assert overview(client, BOARD)["queue"][0]["volunteers"] == [BOARD]


def test_staff_pause_from_the_site_and_feature_switch(client, board, monkeypatch):
    assert act(client, STAFF, "pause").status_code == 200
    assert overview(client, BOARD)["paused"] is True
    assert act(client, OTHER_BOARD, "join", number=board).status_code == 409
    assert act(client, STAFF, "resume").status_code == 200
    monkeypatch.setenv("TRIAL_BOARD_ENABLED", "false")
    assert client.get(f"/trial-board/site/overview?user_id={STAFF}").status_code == 503
    assert act(client, STAFF, "pause").status_code == 503


def test_staff_see_and_settle_messages_that_did_not_send(client, board):
    with app.app_context():
        service = TrialBoard(db.engine)
        service.acquire_worker("bot")
        first = service.next_job("bot")
        service.finish_job(first, "failed", error="Discord transport failure")
        service.report_problem("Trial staff channel: the bot cannot send messages there.")

    staff = overview(client, STAFF)["staff"]
    assert staff["bot_problem"] == "Trial staff channel: the bot cannot send messages there."
    assert staff["issues"] == [
        {"id": first["id"], "trial": board, "kind": first["kind"], "status": "failed", "applicant": TRIALIST}]

    # Staff only; and a receipt cannot be recorded from the site.
    assert act(client, BOARD, "recover", delivery=first["id"], status="pending").status_code == 409
    assert act(client, STAFF, "recover", delivery=first["id"], status="sent", message=1, channel=100).status_code == 400
    assert act(client, STAFF, "recover", delivery=first["id"], status="pending").status_code == 200
    assert overview(client, STAFF)["staff"]["issues"] == []

    with app.app_context():
        second = service.next_job("bot")
        assert second["id"] == first["id"]
        service.finish_job(second, "uncertain", error="Discord transport failure")
    assert act(client, STAFF, "recover", delivery=first["id"], status="cancelled").status_code == 200
    assert overview(client, STAFF)["staff"]["issues"] == []
