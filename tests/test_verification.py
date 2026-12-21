from datetime import datetime, timedelta, timezone

import pytest
from app import app, db
from endpoints import verification as gate
from models.models import Users
from models.verification import Attempt

UID = "111222333444555666"
FRIEND = "222333444555666777"
EXPIRES = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(gate, "API_KEYS", ["test"])
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", "test")
    monkeypatch.setenv("TURNSTILE_HOSTNAME", "site.test")
    monkeypatch.setattr(gate, "fetch_skill_levels", lambda name: {"Overall": 500})
    with app.test_client() as client, app.app_context():
        db.create_all()
        db.session.add(Users(discord_id=FRIEND, runescape_name="Alice", is_member=True))
        db.session.commit()
        yield client
        db.session.remove()
        db.drop_all()


def check(client, mocker, **changes):
    payload = dict(success=True, hostname="site.test", action="verify", cdata=UID)
    mocker.patch.object(gate.requests, "post").return_value.json.return_value = {**payload, **changes}
    return client.post("/verification", json=dict(discord_id=UID, token="token", ip="127.0.0.1"))


def test_referral_needs_verified_account_and_named_approval(client, mocker):
    hiscores = mocker.patch.object(gate, "fetch_skill_levels")
    bot = mocker.patch.object(gate, "verify_discord_member")
    attempt = check(client, mocker).json["attempt"]
    bot.assert_not_called()
    data = dict(attempt=attempt, source="Friend", friend_id=FRIEND)
    assert client.post("/verification/finish", json=dict(**data, discord_id=FRIEND)).status_code == 409
    bot.return_value = {"status": "waiting", "channel": "19", "expires": EXPIRES}
    data["discord_id"] = UID
    assert client.post("/verification/finish", json=data).json["status"] == "waiting"
    assert client.post("/verification/finish", json=data).status_code == 409
    bot.assert_called_once_with(UID, None, "request", FRIEND)
    answer = dict(discord_id=UID, channel="19", accept=True)
    assert client.post("/verification/answer", json=dict(**answer, friend=UID)).status_code == 409
    bot.return_value = {"status": "verified"}
    answer["friend"] = FRIEND
    assert client.post("/verification/answer", json=answer).status_code == 200
    bot.assert_called_with(UID, None, "guest")
    hiscores.assert_not_called()
    assert Attempt.query.one().rsn is None
    assert client.post("/verification/answer", json=answer).status_code == 409
    assert bot.call_count == 2


def test_decline_keeps_gate_closed(client, mocker):
    bot = mocker.patch.object(gate, "verify_discord_member",
                             return_value={"status": "waiting", "channel": "21", "expires": EXPIRES})
    data = dict(discord_id=UID, attempt=check(client, mocker).json["attempt"], source="Friend", friend_id=FRIEND)
    assert client.post("/verification/finish", json=data).status_code == 200
    assert client.post("/verification/answer", json=dict(discord_id=UID, friend=FRIEND, channel="21",
                                                        accept=False)).json["status"] == "declined"
    data["attempt"] = check(client, mocker).json["attempt"]
    assert client.post("/verification/finish", json=data).status_code == 429
    bot.assert_called_once()


def test_challenge_and_rate_limit(client, mocker):
    bot = mocker.patch.object(gate, "verify_discord_member")
    for change in [dict(success=False), dict(cdata=FRIEND), dict(hostname="elsewhere"),
                   dict(action="other"), dict(success=False)]:
        assert check(client, mocker, **change).status_code == 400
    assert check(client, mocker).status_code == 429
    assert Attempt.query.filter_by(status="checked").count() == 0
    assert client.get("/verification/attempts?viewer=" + UID).status_code == 403
    bot.assert_not_called()


def test_applicant_and_duplicate(client, mocker):
    bot = mocker.patch.object(gate, "verify_discord_member", return_value={"status": "verified"})
    data = dict(discord_id=UID, attempt=check(client, mocker).json["attempt"], source="Applicant")
    assert client.post("/verification/finish", json=data).status_code == 400
    assert client.post("/verification/finish", json=dict(**data, rsn="Alice")).status_code == 409
    bot.assert_not_called()
    assert client.post("/verification/finish", json=dict(**data, rsn="Bob")).json["total"] == 500
    bot.assert_called_once_with(UID, "Bob", "applicant", None)
    assert client.post("/verification/status", json=data).json == {"status": "verified", "checked": False}
    assert gate.taken("BOB", FRIEND)
    assert gate.taken("ALICE", UID)


def test_search_requires_fresh_check_for_same_user(client, mocker):
    mocker.patch.object(gate, "verify_discord_member", return_value={"status": "unverified"})
    search = mocker.patch.object(gate, "search_discord_inviters", return_value=[{"id": FRIEND}])
    data = dict(discord_id=UID, attempt=check(client, mocker).json["attempt"], query="al")
    assert client.post("/verification/status", json=data).json["checked"]
    assert client.post("/verification/inviters", json={**data, "discord_id": FRIEND}).status_code == 409
    assert client.post("/verification/inviters", json={**data, "query": "a"}).json["members"] == []
    assert client.post("/verification/inviters", json=data).json["members"] == [{"id": FRIEND}]
    attempt = Attempt.query.one()
    attempt.searches = 30
    db.session.commit()
    assert client.post("/verification/inviters", json=data).status_code == 429
    attempt.created -= timedelta(minutes=11)
    db.session.commit()
    assert not client.post("/verification/status", json=data).json["checked"]
    assert client.post("/verification/inviters", json=data).status_code == 409
    search.assert_called_once_with(UID, "al")


def test_member_status_needs_no_attempt_and_tracks_rejoins(client, mocker):
    bot = mocker.patch.object(gate, "verify_discord_member", return_value={"status": "verified"})
    data = {"discord_id": UID}
    assert client.post("/verification/status", json=data).json["status"] == "verified"
    bot.assert_called_once_with(UID, None, "status")
    assert Attempt.query.count() == 0
    bot.return_value = {"status": "unverified"}
    assert client.post("/verification/status", json=data).json == {"status": "unverified", "checked": False}
    db.session.add(Attempt(discord_id=UID, status="waiting", channel="19",
                           expires=datetime.now(timezone.utc) + timedelta(hours=1)))
    db.session.commit()
    assert client.post("/verification/status", json=data).json["channel"] == "19"
    bot.return_value = {}
    assert client.post("/verification/status", json=data).status_code == 503
