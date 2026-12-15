"""A clan member leaving the Discord server is removed from the clan and tracked
until staff confirm the in-game removal."""
import uuid

import pytest
from app import app, db
from models.models import ClanDeparture, Users
from services import clan_membership

MEMBER = "444555666"
STAFF = "111222333"


@pytest.fixture
def client():
    app.config['TESTING'] = True
    with app.test_client() as client:
        with app.app_context():
            db.create_all()
            yield client
            db.session.remove()
            db.drop_all()


@pytest.fixture
def roles(monkeypatch):
    """Records any Discord role change that is asked for."""
    calls = []
    monkeypatch.setattr(clan_membership, "add_discord_role", lambda user, role: calls.append(role))
    monkeypatch.setattr(clan_membership, "remove_discord_roles", lambda user, removed: calls.extend(removed))
    return calls


def add_user(is_member=True, rank="Trialist"):
    db.session.add(Users(discord_id=MEMBER, runescape_name="Zezima", alt_names=["Zezima Alt"], rank=rank,
                         is_member=is_member, is_active=True, rank_points=12, time_points=10))
    db.session.commit()


def leave(client):
    return client.post("/clan-departures", json={"discord_id": MEMBER})


def test_member_leaving_is_removed_from_the_clan_and_left_pending_for_staff(client, roles):
    add_user()

    response = leave(client)

    assert response.status_code == 201
    departure = response.get_json()["departure"]
    assert (departure["discord_id"], departure["runescape_name"], departure["alt_names"]) == \
        (MEMBER, "Zezima", ["Zezima Alt"])
    assert (departure["previous_rank"], departure["status"], departure["actioned_by"]) == ("Trialist", "pending", None)
    user = Users.query.filter_by(discord_id=MEMBER).first()
    assert (user.is_member, user.rank, user.time_points, user.rank_points) == (False, "Guest", 0, 2)
    assert roles == []   # they are no longer in the server
    assert [d["id"] for d in client.get("/clan-departures").get_json()] == [departure["id"]]


def test_guests_and_strangers_leaving_need_nothing(client, roles):
    assert leave(client).get_json() == {"departure": None}   # no site account
    add_user(is_member=False, rank="Guest")
    assert leave(client).get_json() == {"departure": None}
    assert ClanDeparture.query.count() == 0


def test_the_same_leave_reported_twice_makes_one_departure(client, roles):
    add_user()

    assert leave(client).status_code == 201
    assert leave(client).get_json() == {"departure": None}
    assert ClanDeparture.query.count() == 1


def test_staff_confirmation_settles_the_departure_and_the_first_one_is_kept(client, roles):
    add_user()
    departure_id = leave(client).get_json()["departure"]["id"]

    posted = client.patch(f"/clan-departures/{departure_id}", json={"discord_message_id": 999})
    assert posted.get_json()["discord_message_id"] == "999"

    actioned = client.post(f"/clan-departures/{departure_id}/action", json={"actioned_by": STAFF}).get_json()
    assert (actioned["status"], actioned["actioned_by"]) == ("actioned", STAFF)
    assert actioned["actioned_at"] is not None
    assert client.get("/clan-departures").get_json() == []

    again = client.post(f"/clan-departures/{departure_id}/action", json={"actioned_by": "someone else"}).get_json()
    assert (again["actioned_by"], again["actioned_at"]) == (STAFF, actioned["actioned_at"])


def test_bad_requests(client, roles):
    add_user()
    departure_id = leave(client).get_json()["departure"]["id"]

    assert client.post("/clan-departures", json={}).status_code == 400
    assert client.post(f"/clan-departures/{departure_id}/action", json={}).status_code == 400
    assert client.patch(f"/clan-departures/{departure_id}", json={}).status_code == 400
    assert client.post(f"/clan-departures/{uuid.uuid4()}/action", json={"actioned_by": STAFF}).status_code == 404
    assert client.post("/clan-departures/not-a-uuid/action", json={"actioned_by": STAFF}).status_code == 404
