"""Diary, raid tier and rank applications are queued and pinged as one hourly digest."""
import datetime

import pytest

from app import app, db
from helper import application_notifications as notifications
from models.models import ApplicationStaffPing, ClanRanks, RankApplications, Users

NOW = datetime.datetime(2026, 12, 14, 18, 0, tzinfo=datetime.timezone.utc)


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
def sent(monkeypatch):
    messages = []
    monkeypatch.setattr(notifications, "discord_sync_enabled", lambda: True)
    monkeypatch.setattr(notifications, "send_discord_channel_message",
                        lambda message, **kwargs: messages.append((message, kwargs)) or True)
    return messages


def queue(name, minutes_ago, rank="Gold", status="Pending"):
    application = RankApplications(user_id=name, runescape_name=name, desired_rank=rank, status=status)
    db.session.add(application)
    db.session.commit()
    db.session.add(ApplicationStaffPing(kind="rank", application_id=str(application.id), runescape_name=name,
                                        detail=f"{rank} rank", queued_at=NOW - datetime.timedelta(minutes=minutes_ago)))
    db.session.commit()
    return application


def test_submitting_queues_instead_of_pinging(client, sent):
    db.session.add_all([
        Users(discord_id="1", runescape_name="Zezima", rank="Bronze", rank_points=500,
              join_date=datetime.datetime(2020, 1, 1)),
        ClanRanks(rank_name="Bronze", rank_order=1, rank_minimum_points=0, rank_minimum_days=0),
        ClanRanks(rank_name="Gold", rank_order=3, rank_minimum_points=100, rank_minimum_days=0),
    ])
    db.session.commit()

    response = client.post("/applications/rank", json={"user_id": "1", "rank": "Gold", "rank_order": 3})

    assert response.status_code == 201
    assert sent == []
    ping = ApplicationStaffPing.query.one()
    assert (ping.kind, ping.runescape_name, ping.detail) == ("rank", "Zezima", "Gold rank")
    assert ping.application_id == str(RankApplications.query.one().id)


def test_digest_waits_for_fifteen_quiet_minutes(client, sent):
    queue("Early", minutes_ago=50)
    queue("Late", minutes_ago=14)

    assert notifications.send_application_digest(NOW) == "waiting"
    assert sent == [] and ApplicationStaffPing.query.count() == 2

    # The next top of the hour: one ping covering both.
    assert notifications.send_application_digest(NOW + datetime.timedelta(hours=1)) == "sent"
    (message, kwargs), = sent
    assert kwargs["mention_roles"] == ["Staff"] and kwargs["channel_name"] == "new-applications"
    assert message.startswith("2 applications are waiting for review.")
    assert "Rank (2): <https://stabilityosrs.com/applications?tab=ranks>" in message
    assert "- **Early**: Gold rank\n- **Late**: Gold rank" in message
    assert ApplicationStaffPing.query.count() == 0
    assert notifications.send_application_digest(NOW + datetime.timedelta(hours=2)) == "empty"


def test_digest_leaves_out_applications_already_reviewed(client, sent):
    queue("Open", minutes_ago=30)
    queue("Done", minutes_ago=30, status="Accepted")

    assert notifications.send_application_digest(NOW) == "sent"
    assert "1 application is waiting" in sent[0][0] and "Done" not in sent[0][0]


def test_no_ping_when_everything_was_already_reviewed(client, sent):
    queue("Done", minutes_ago=30, status="Rejected")

    assert notifications.send_application_digest(NOW) == "empty"
    assert sent == [] and ApplicationStaffPing.query.count() == 0


def test_failed_send_keeps_the_queue_for_the_next_hour(client, sent, monkeypatch):
    queue("Open", minutes_ago=30)
    monkeypatch.setattr(notifications, "send_discord_channel_message", lambda message, **kwargs: False)

    assert notifications.send_application_digest(NOW) == "failed"
    assert ApplicationStaffPing.query.count() == 1


def test_long_digest_is_split_and_pings_once(client, sent):
    for index in range(60):
        queue(f"Player number {index:02d}", minutes_ago=30, rank="Completionist")

    assert notifications.send_application_digest(NOW) == "sent"
    assert len(sent) > 1 and all(len(message) <= 1900 for message, _ in sent)
    assert [kwargs["mention_roles"] for _, kwargs in sent] == [["Staff"]] + [[]] * (len(sent) - 1)
    assert sum(message.count("- **Player") for message, _ in sent) == 60


def test_endpoint_runs_the_digest(client, sent):
    assert client.post("/applications/staff-digest").json == {"result": "empty"}
