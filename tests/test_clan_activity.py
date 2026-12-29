"""Regression tests for snapshot gaps, daily publication, and staff access."""

from datetime import datetime, timedelta, timezone

import pytest

import app as backend
from app import app, db
from models.clan_activity import ClanActivityReport, ClanActivitySnapshot
from models.clan_roster import ClanAccount
from models.models import Users
from services import clan_activity
from services.clan_activity import Snapshot, WomError, normalize_snapshots, summarize_window


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setitem(app.config, "TESTING", True)
    monkeypatch.setattr(backend, "API_KEYS", ["test-api"])
    monkeypatch.setenv("CLAN_ACTIVITY_API_KEY", "test-activity")
    with app.app_context():
        db.create_all()
        yield app.test_client()
        db.session.remove()
        db.drop_all()


def wom_snapshot(player_id, at, xp):
    return {
        "player": {"id": player_id},
        "data": {
            "playerId": player_id,
            "createdAt": at.isoformat(),
            "data": {
                "skills": {"runecrafting": {"experience": xp}, "overall": {"experience": xp}},
                "bosses": {"yama": {"kills": -1}},
                "activities": {"clue_scrolls_all": {"score": 1}, "clue_scrolls_easy": {"score": 1}},
            },
        },
    }


def test_normalizes_only_ranked_metrics_and_uses_source_timestamp():
    now = datetime.now(timezone.utc)
    entry = wom_snapshot(10, now - timedelta(hours=1), 200)
    (snapshot,) = normalize_snapshots([entry, entry, {"player": {"id": 11}, "data": None}], now)
    assert snapshot.observed_at == now - timedelta(hours=1)
    assert snapshot.metrics == {"skills:runecrafting": 200, "activities:clue_scrolls_easy": 1}
    with pytest.raises(WomError):
        normalize_snapshots([entry, {"player": {"id": 12}, "data": {}}], now)


def test_summarizes_pairs_within_window_without_counting_resets_or_rank_thresholds():
    now = datetime.now(timezone.utc)

    def snapshot(player, days_ago, metrics):
        return Snapshot(player, now - timedelta(days=days_ago), metrics)

    skill = "skills:slayer"
    raid = "bosses:chambers_of_xeric"
    boss = "bosses:yama"
    roster = {1: "Main", 2: "Alt", 3: "Other", 4: "Unknown"}
    by_player = {
        1: [
            snapshot(1, 20, {skill: 10}),
            snapshot(1, 7, {skill: 50, raid: 15}),
            snapshot(1, 5, {skill: 75, raid: 10, boss: 5}),
            snapshot(1, 0, {skill: 100, raid: 11, boss: 5}),
        ],
        2: [snapshot(2, 6, {skill: 100}), snapshot(2, 1, {skill: 100})],
        3: [snapshot(3, 12, {boss: 5}), snapshot(3, 4, {boss: 6})],
        4: [snapshot(4, 1, {skill: 500})],
        5: [snapshot(5, 2, {skill: 500}), snapshot(5, 1, {skill: 999})],
    }
    week = summarize_window(roster, by_player, now, 7)
    month = summarize_window(roster, by_player, now, 30)
    assert (week["active_accounts"], week["observed_accounts"], week["covered_accounts"]) == (1, 2, 2)
    assert week["activity"]["skills"] == [{"metric": "slayer", "accounts": 1, "gain": 50}]
    assert week["activity"]["raids"] == [{"metric": "chambers_of_xeric", "accounts": 1, "gain": 1}]
    assert week["activity"]["bosses"] == []
    assert [member["rsn"] for member in week["members"]] == ["Main"]
    assert month["active_accounts"] == 2
    assert month["covered_accounts"] == 0
    assert month["activity"]["bosses"] == [{"metric": "yama", "accounts": 1, "gain": 1}]
    assert summarize_window({2: "Alt"}, by_player, now, 7)["active_accounts"] == 0
    assert summarize_window({4: "Unknown"}, by_player, now, 7)["active_accounts"] is None


def test_collects_and_serves_daily_report_only_for_active_staff(client, monkeypatch):
    now = datetime.now(timezone.utc)
    db.session.add_all([
        ClanAccount(wom_player_id=1, rsn="Tracked", role="iron"),
        ClanAccount(wom_player_id=2, rsn="Missing", role="miner"),
        ClanAccount(wom_player_id=3, rsn="Left", role="iron", in_clan=False),
        Users(discord_id="staff", runescape_name="Staff", is_admin=True),
        Users(discord_id="member", runescape_name="Member", is_admin=False),
        Users(discord_id="former", runescape_name="Former", is_admin=True, is_active=False),
    ])
    db.session.commit()
    headers = {"X-API-Key": "test-api", "X-Clan-Activity-Key": "test-activity", "X-Staff-Discord-Id": "staff"}
    url = "/clan/activity"
    assert client.get(url, headers=headers).json == {"latest": None, "history": []}
    db.session.rollback()

    payload = [wom_snapshot(1, now - timedelta(days=1), 50), wom_snapshot(3, now, 150)]
    monkeypatch.setattr(clan_activity, "fetch_group_bulk_hiscores", lambda: payload)
    clan_activity.collect_daily_report()
    assert client.get(url, headers=headers).json["history"][0]["active_7"] is None
    db.session.rollback()

    payload[0] = wom_snapshot(1, now, 100)
    clan_activity.collect_daily_report()
    clan_activity.collect_daily_report()
    assert ClanActivitySnapshot.query.count() == 2
    assert ClanActivityReport.query.count() == 1
    db.session.rollback()

    payload[:] = [wom_snapshot(3, now, 150)]
    with pytest.raises(WomError, match="active clan roster"):
        clan_activity.collect_daily_report()

    response = client.get(url, headers=headers)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "private, no-store"
    assert response.json["latest"]["fresh_snapshots"] == 1
    assert response.json["latest"]["roster_count"] == 2
    assert response.json["history"][0]["active_30"] == 1
    assert response.json["latest"]["windows"]["7"]["activity"]["skills"][0]["gain"] == 50
    assert client.get(url).status_code == 401
    assert client.get(url, headers={**headers, "X-API-Key": "wrong"}).status_code == 401
    for header, value in [
        ("X-Clan-Activity-Key", "test-api"),
        ("X-Staff-Discord-Id", ""),
        ("X-Staff-Discord-Id", "member"),
        ("X-Staff-Discord-Id", "former"),
    ]:
        assert client.get(url, headers={**headers, header: value}).status_code == 403
    monkeypatch.delenv("CLAN_ACTIVITY_API_KEY")
    assert client.get(url, headers=headers).status_code == 403
