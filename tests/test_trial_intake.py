"""Accepting a clan application on the website starts that member's trial.

conftest.py drops the new_stability schema in whatever database DATABASE_URL
points at, so this file refuses to run unless that is a *_test database.
"""
import os
import time

import pytest
import sqlalchemy as sa

if not os.getenv("DATABASE_URL", "").endswith("_test"):
    pytest.exit("Point DATABASE_URL at a *_test database; conftest drops new_stability.", returncode=1)

from app import app, db
from models.models import ClanApplications, Users
from models.trial_board import jobs, state, trials

APPLICANT = "700000000000000001"
CHANNEL = "800000000000000001"

SETTINGS = {
    "TRIAL_BOARD_ENABLED": "true",
    "TRIAL_BOARD_GUILD_ID": "1",
    "TRIAL_BOARD_QUEUE_CHANNEL_ID": "100",
    "TRIAL_BOARD_STAFF_CHANNEL_ID": "200",
    "TRIAL_BOARD_STAFF_ROLE_IDS": "300",
    "TRIAL_BOARD_VOLUNTEER_ROLE_IDS": "400",
    "TRIAL_BOARD_TRIAL_DAYS": "14",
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
def clean(monkeypatch):
    monkeypatch.delenv("RAILWAY_ENVIRONMENT_NAME", raising=False)
    for name, value in SETTINGS.items():
        monkeypatch.setenv(name, value)
    with app.app_context():
        with db.engine.begin() as c:
            c.execute(state.insert().values(id=1, paused=True))
    yield
    with app.app_context():
        db.session.remove()
        with db.engine.begin() as c:
            c.execute(sa.text("TRUNCATE new_stability.trial_board_state, new_stability.trial_board_config, new_stability.trial_board_jobs, "
                              "new_stability.trial_board_requests, new_stability.trial_board_audit, "
                              "new_stability.trial_board_feedback, new_stability.trial_board_assignments, "
                              "new_stability.trial_board_trials "
                              "RESTART IDENTITY CASCADE"))
        ClanApplications.query.delete()
        Users.query.filter_by(discord_id=APPLICANT).delete()
        db.session.commit()


@pytest.fixture
def client():
    return app.test_client()


def pending_application(channel=CHANNEL):
    with app.app_context():
        db.session.add(Users(discord_id=APPLICANT, runescape_name="Trialist", rank="Applied",
                             is_member=False, is_active=True, is_admin=False))
        # Accepting needs the applicant to have been invited first.
        application = ClanApplications(user_id=APPLICANT, runescape_name="Trialist", status="Invited",
                                       discord_channel_id=channel)
        db.session.add(application)
        db.session.commit()
        return str(application.id)


def all_trials():
    with app.app_context():
        with db.engine.connect() as c:
            return [dict(r) for r in c.execute(sa.select(trials)).mappings()]


def test_accept_starts_a_two_week_trial_in_the_application_channel(client):
    application = pending_application()
    before = int(time.time())

    assert client.put(f"/applications/{application}/accept").status_code == 200

    [trial] = all_trials()
    assert trial["applicant"] == int(APPLICANT)
    assert trial["channel"] == int(CHANNEL)
    assert trial["status"] == "open"
    assert before + 14 * 86400 <= trial["deadline"] <= int(time.time()) + 14 * 86400
    with app.app_context():
        assert Users.query.filter_by(discord_id=APPLICANT).first().rank == "Trialist"
        with db.engine.connect() as c:
            kinds = sorted(c.execute(sa.select(jobs.c.kind)).scalars())
    # Queued while the board is still paused; nothing is sent until staff resume it.
    assert kinds == ["card", "welcome"]


def test_accept_without_a_known_channel_still_starts_a_trial(client):
    application = pending_application(channel=None)

    assert client.put(f"/applications/{application}/accept").status_code == 200

    [trial] = all_trials()
    assert trial["channel"] is None


def test_accepting_twice_keeps_one_trial(client):
    application = pending_application()

    assert client.put(f"/applications/{application}/accept").status_code == 200
    assert client.put(f"/applications/{application}/accept").status_code == 400   # already accepted

    assert len(all_trials()) == 1


def test_feature_off_accepts_without_a_trial(client, monkeypatch):
    monkeypatch.setenv("TRIAL_BOARD_ENABLED", "false")
    application = pending_application()

    assert client.put(f"/applications/{application}/accept").status_code == 200

    assert all_trials() == []


def test_broken_trial_configuration_never_blocks_acceptance(client, monkeypatch):
    monkeypatch.setenv("TRIAL_BOARD_STAFF_ROLE_IDS", "")
    application = pending_application()

    assert client.put(f"/applications/{application}/accept").status_code == 200

    assert all_trials() == []
    with app.app_context():
        assert ClanApplications.query.first().status == "Accepted"
