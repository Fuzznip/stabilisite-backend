"""Removing a member from the clan: membership, rank, time points and Discord roles."""
import pytest
from app import app, db
from endpoints import users as endpoints  # noqa: F401  (registers the route)
from helper import membership
from models.models import Users

MEMBER = "444555666"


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
    """Records the Discord role changes the endpoint asks for."""
    calls = {"added": [], "removed": []}
    monkeypatch.setattr(membership, "add_discord_role", lambda user, role: calls["added"].append(role))
    monkeypatch.setattr(membership, "remove_discord_roles", lambda user, removed: calls["removed"].extend(removed))
    return calls


def add_user(rank="Trialist", is_member=True):
    user = Users(discord_id=MEMBER, runescape_name="Zezima", rank=rank, is_member=is_member, is_active=True,
                 rank_points=0, time_points=0)
    db.session.add(user)
    db.session.commit()
    return user


def test_removed_member_becomes_a_guest_and_loses_their_old_rank_role(client, roles):
    add_user(rank="Trialist")

    response = client.put(f"/users/{MEMBER}/remove_from_clan")

    assert response.status_code == 200
    user = Users.query.filter_by(discord_id=MEMBER).first()
    assert (user.rank, user.is_member) == ("Guest", False)
    assert roles["added"] == ["Guest"]
    assert sorted(roles["removed"]) == ["Member", "Trialist"]


def test_removal_never_takes_the_guest_role_back(client, roles):
    add_user(rank="Guest")

    assert client.put(f"/users/{MEMBER}/remove_from_clan").status_code == 200
    assert roles["removed"] == ["Member"]


def test_non_member_cannot_be_removed(client, roles):
    add_user(rank="Guest", is_member=False)

    assert client.put(f"/users/{MEMBER}/remove_from_clan").status_code == 400
    assert roles == {"added": [], "removed": []}
