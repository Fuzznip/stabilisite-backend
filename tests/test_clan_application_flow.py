"""The clan application lifecycle: Pending -> Invited -> Accepted, with the
minimum-requirements check deciding what staff can do with a new application."""
import pytest
from app import app, db
from endpoints import applications as endpoints
from helper.clan_requirements import COMBAT_LEVEL, TOTAL_LEVEL, RequirementResult
from models.models import ClanApplications, Users

APPLICANT = "111222333"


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
def hiscores(monkeypatch):
    """Sets what the hiscores check returns: (total, combat), or None for a failed lookup."""
    state = {"levels": (2000, 120)}

    def check(runescape_name):
        if state["levels"] is None:
            return None
        total, combat = state["levels"]
        return [RequirementResult(TOTAL_LEVEL, 1750, total), RequirementResult(COMBAT_LEVEL, 110, combat)]

    monkeypatch.delenv("CLAN_MIN_TOTAL_LEVEL", raising=False)
    monkeypatch.delenv("CLAN_MIN_COMBAT_LEVEL", raising=False)
    monkeypatch.setattr(endpoints, "check_clan_requirements", check)
    return state


def apply(client, name="Zezima"):
    return client.post("/applications", json={
        "user_id": APPLICANT, "runescape_name": name, "referral": "Reddit", "reason": "PvM", "goals": "Max",
    })


def test_application_meeting_requirements_is_pending_with_levels_recorded(client, hiscores):
    response = apply(client)

    assert response.status_code == 200
    body = response.get_json(force=True)
    assert body["status"] == "Pending"
    assert body["meets_requirements"] is True
    assert (body["total_level"], body["combat_level"]) == (2000, 120)
    assert (body["minimum_total_level"], body["minimum_combat_level"]) == (1750, 110)
    assert Users.query.filter_by(discord_id=APPLICANT).first().rank == "Applied"


def test_application_below_requirements_is_created_but_applicant_stays_a_guest(client, hiscores):
    hiscores["levels"] = (1500, 120)

    body = apply(client).get_json(force=True)

    assert body["status"] == "Pending"
    assert body["meets_requirements"] is False
    assert Users.query.filter_by(discord_id=APPLICANT).first().rank == "Guest"


def test_application_below_requirements_cannot_be_accepted_only_rejected(client, hiscores):
    hiscores["levels"] = (1500, 120)
    application_id = apply(client).get_json(force=True)["id"]

    assert client.put(f"/applications/{application_id}/invite").status_code == 400
    assert client.put(f"/applications/{application_id}/accept").status_code == 400
    assert client.put(f"/applications/{application_id}/reject", json={"verdict_reason": "Below reqs"}).status_code == 200
    assert db.session.get(ClanApplications, application_id).status == "Rejected"


def test_failed_hiscores_lookup_leaves_the_decision_to_staff(client, hiscores):
    hiscores["levels"] = None
    body = apply(client).get_json(force=True)

    assert body["meets_requirements"] is None
    assert client.put(f"/applications/{body['id']}/invite").status_code == 200


def test_trial_can_only_start_after_the_invitation(client, hiscores):
    application_id = apply(client).get_json(force=True)["id"]

    assert client.put(f"/applications/{application_id}/accept").status_code == 400

    invited = client.put(f"/applications/{application_id}/invite")
    assert invited.status_code == 200
    assert invited.get_json(force=True)["status"] == "Invited"
    assert client.put(f"/applications/{application_id}/invite").status_code == 400

    assert client.put(f"/applications/{application_id}/accept").status_code == 200
    user = Users.query.filter_by(discord_id=APPLICANT).first()
    assert db.session.get(ClanApplications, application_id).status == "Accepted"
    assert (user.rank, user.is_member) == ("Trialist", True)


def test_invited_application_can_be_cancelled(client, hiscores):
    application_id = apply(client).get_json(force=True)["id"]
    client.put(f"/applications/{application_id}/invite")

    assert client.put(f"/applications/{application_id}/reject", json={"verdict_reason": "Left"}).status_code == 200
    assert db.session.get(ClanApplications, application_id).status == "Rejected"
    assert Users.query.filter_by(discord_id=APPLICANT).first().rank == "Guest"


def test_invitation_failing_in_discord_leaves_the_application_pending(client, hiscores, monkeypatch):
    application_id = apply(client).get_json(force=True)["id"]
    monkeypatch.setattr(endpoints, "discord_sync_enabled", lambda: True)
    monkeypatch.setattr(endpoints, "send_clan_invitation", lambda application: False)

    assert client.put(f"/applications/{application_id}/invite").status_code == 502
    assert db.session.get(ClanApplications, application_id).status == "Pending"


def test_cannot_apply_twice_while_under_review(client, hiscores):
    application_id = apply(client).get_json(force=True)["id"]
    assert apply(client).status_code == 400

    client.put(f"/applications/{application_id}/invite")
    assert apply(client).status_code == 400
    assert ClanApplications.query.count() == 1


def test_applying_again_while_below_requirements_rechecks_the_same_application(client, hiscores):
    hiscores["levels"] = (1500, 120)
    first = apply(client).get_json(force=True)

    hiscores["levels"] = (1760, 120)
    second = apply(client, name="Zezima II").get_json(force=True)

    assert second["id"] == first["id"]
    assert second["meets_requirements"] is True
    assert second["runescape_name"] == "Zezima II"
    assert ClanApplications.query.count() == 1
    assert Users.query.filter_by(discord_id=APPLICANT).first().rank == "Applied"


def test_no_cooldown_after_a_requirements_rejection(client, hiscores):
    hiscores["levels"] = (1500, 120)
    application_id = apply(client).get_json(force=True)["id"]
    client.put(f"/applications/{application_id}/reject", json={"verdict_reason": "Below reqs"})

    hiscores["levels"] = (1760, 120)
    response = apply(client)

    assert response.status_code == 200
    assert response.get_json(force=True)["id"] != application_id


def test_cooldown_after_any_other_rejection(client, hiscores):
    application_id = apply(client).get_json(force=True)["id"]
    client.put(f"/applications/{application_id}/reject", json={"verdict_reason": "Not a fit"})

    response = apply(client)

    assert response.status_code == 400
    assert b"rejected less than 30 days ago" in response.data


def test_client_cannot_set_review_fields(client, hiscores):
    hiscores["levels"] = (1500, 120)
    response = client.post("/applications", json={
        "user_id": APPLICANT, "runescape_name": "Zezima", "status": "Accepted", "meets_requirements": True,
    })

    body = response.get_json(force=True)
    assert body["status"] == "Pending"
    assert body["meets_requirements"] is False


@pytest.fixture
def discord_membership(monkeypatch):
    """Turns on the Discord membership check; set state["in_server"] to True, False, or None (bot unreachable)."""
    state = {"in_server": True}
    monkeypatch.setattr(endpoints, "discord_sync_enabled", lambda: True)
    monkeypatch.setattr(endpoints, "is_discord_server_member", lambda user_id: state["in_server"])
    return state


def test_applicant_not_in_the_discord_server_is_turned_away(client, hiscores, discord_membership):
    discord_membership["in_server"] = False

    response = apply(client)

    assert response.status_code == 400
    assert b"not in the Discord server" in response.data
    assert ClanApplications.query.count() == 0
    assert Users.query.filter_by(discord_id=APPLICANT).first() is None


def test_application_is_held_back_when_discord_membership_cannot_be_checked(client, hiscores, discord_membership):
    discord_membership["in_server"] = None

    assert apply(client).status_code == 503
    assert ClanApplications.query.count() == 0


def test_applicant_in_the_discord_server_can_apply(client, hiscores, discord_membership):
    response = apply(client)

    assert response.status_code == 200
    assert response.get_json(force=True)["status"] == "Pending"


def test_rejected_applicant_is_told_why(client, hiscores, monkeypatch):
    sent = []
    monkeypatch.setattr("helper.application_notifications.send_discord_dm",
                        lambda user_id, message: sent.append((user_id, message)) or True)
    first = apply(client).get_json(force=True)["id"]
    client.put(f"/applications/{first}/reject", json={"verdict_reason": "Not active enough yet"})

    (user_id, message), = sent
    assert user_id == APPLICANT
    assert "for the following reason:\n\nNot active enough yet" in message


def test_rejection_without_a_reason_still_tells_the_applicant(client, hiscores, monkeypatch):
    sent = []
    monkeypatch.setattr("helper.application_notifications.send_discord_dm",
                        lambda user_id, message: sent.append(message) or True)
    application_id = apply(client).get_json(force=True)["id"]
    client.put(f"/applications/{application_id}/reject", json={})

    assert "was not accepted at this time." in sent[0] and "No reason provided" not in sent[0]
