"""Regression tests for snapshot gaps, daily publication, and staff access."""

from datetime import date, datetime, timedelta, timezone

import pytest

import app as backend
from app import app, db
from models.clan_activity import ClanActivityInterval, ClanActivityReport, ClanActivitySnapshot
from models.clan_roster import ClanAccount
from models.models import Users
from services import clan_activity
from services.clan_activity import WomError, normalize_snapshots
from services.clan_engagement import build_comparison, comparison_periods, midnight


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


def test_calendar_boundaries_compare_closed_periods_and_regular_ytd():
    today = date(2027, 1, 2)
    assert [period.label for period in comparison_periods(today, "month")[:2]] == ["Dec 2026", "Nov 2026"]
    assert [period.label for period in comparison_periods(today, "quarter")[:2]] == ["Q4 2026", "Q3 2026"]
    assert [period.label for period in comparison_periods(today, "year")[:2]] == ["Q4 2026", "Q4 2025"]
    assert [period.label for period in comparison_periods(today, "annual")[:2]] == ["2026", "2025"]
    new_year_ytd = comparison_periods(date(2027, 1, 1), "ytd")[0]
    assert new_year_ytd.label == "2027 YTD" and new_year_ytd.start == new_year_ytd.end
    assert [period.end for period in comparison_periods(date(2028, 2, 29), "ytd")[:2]] == [
        date(2028, 2, 29), date(2027, 3, 1),
    ]


def test_calendar_rollups_dedupe_member_and_activity_while_preserving_coverage(client):
    def profile(name, joined_on=None):
        return {"rsn": name, "joined_on": joined_on}

    members = {"1": profile("Main"), "2": profile("Other"), "3": profile("New", "2026-12-01")}
    for day in (date(2026, 11, 1), date(2026, 11, 30), date(2026, 12, 1), date(2026, 12, 31)):
        db.session.add(ClanActivityReport(
            report_date=day,
            collected_at=midnight(day),
            roster_count=5,
            fresh_snapshots=4,
            windows={},
            member_roster={"members": members, "links": {}, "unlinked_accounts": 1},
        ))

    def fact(player_id, member_id, before, after, gains):
        return ClanActivityInterval(
            player_id=player_id, member_id=member_id, previous_at=midnight(date.fromisoformat(before)),
            observed_at=midnight(date.fromisoformat(after)), gains=gains,
        )

    db.session.add_all([
        fact(10, "1", "2026-11-01", "2026-11-29", {"bosses:chambers_of_xeric": 2}),
        fact(20, "2", "2026-11-03", "2026-11-05", {"skills:slayer": 20}),
        fact(10, "1", "2026-11-29", "2026-12-01", {"skills:slayer": 1000}),  # straddles boundary
        fact(10, "1", "2026-12-03", "2026-12-08", {"bosses:chambers_of_xeric": 8}),
        fact(11, "1", "2026-12-05", "2026-12-08", {"bosses:theatre_of_blood": 3}),  # same owner's alt
        fact(11, "1", "2026-12-08", "2026-12-30", {}),
        fact(20, "2", "2026-12-03", "2026-12-30", {}),  # observed, no gains
        fact(31, "3", "2026-12-08", "2026-12-10", {"skills:slayer": 70}),
        fact(40, "outside", "2026-12-08", "2026-12-10", {"skills:slayer": 777}),
    ])
    db.session.commit()

    result = build_comparison("month", date(2027, 1, 2), date(2026, 11, 1), date(2026, 12, 31))
    assert result["current"]["active_members"] == 2
    assert result["current"]["observed_members"] == 3
    assert result["current"]["unlinked_accounts"] == 1
    assert result["current"]["categories"] == {"skills": 1, "raids": 1, "bosses": 0, "activities": 0}
    assert result["current"]["retention"] == {"eligible": 2, "retained": 1}
    assert result["prior"]["active_members"] == 2
    assert result["new_member_activation"] == {"activated": 1, "eligible": 1}
    assert result["movement"] == {"stayed": 1, "joined": 1, "returned": 0, "other": 0, "cooled_off": 1}
    main = next(member for member in result["members"] if member["rsn"] == "Main")
    assert main["weeks"] == 1 and not main["gains"]["skills"]
    assert main["gains"]["raids"] == [
        {"metric": "chambers_of_xeric", "gain": 8}, {"metric": "theatre_of_blood", "gain": 3},
    ]
    assert not build_comparison("year", date(2027, 1, 2), date(2026, 11, 1), date(2026, 12, 31))["prior"]["complete"]


def test_daily_collection_links_alts_and_serves_only_active_staff(client, monkeypatch):
    start = midnight(date.today()) + timedelta(hours=10)
    staff = Users(discord_id="staff", runescape_name="Staff", is_admin=True)
    member = Users(discord_id="member", runescape_name="Member", is_admin=False)
    former = Users(discord_id="former", runescape_name="Former", is_admin=True, is_active=False)
    db.session.add_all([staff, member, former])
    db.session.flush()
    main = ClanAccount(wom_player_id=1, rsn="Staff", user_id=staff.id, role="iron")
    alt = ClanAccount(wom_player_id=2, rsn="Staff alt", user_id=staff.id, role="miner")
    db.session.add_all([
        main, alt,
        ClanAccount(wom_player_id=3, rsn="Left", role="iron", in_clan=False),
        ClanAccount(wom_player_id=4, rsn="Unlinked", role="miner"),
    ])
    db.session.commit()
    headers = {"X-API-Key": "test-api", "X-Clan-Activity-Key": "test-activity", "X-Staff-Discord-Id": "staff"}
    url = "/clan/activity"
    assert client.get(url, headers=headers).json["latest"] is None
    db.session.rollback()

    payload = [wom_snapshot(i, start - timedelta(hours=1), xp) for i, xp in [(1, 50), (2, 20), (3, 150), (4, 50)]]
    monkeypatch.setattr(clan_activity, "fetch_group_bulk_hiscores", lambda: payload)
    clan_activity.collect_daily_report(start)
    assert client.get(url, headers=headers).json["latest"]["windows"]["7"]["active_members"] is None
    db.session.rollback()

    payload = [wom_snapshot(i, start + timedelta(hours=1), xp) for i, xp in [(1, 100), (2, 30), (4, 150)]]
    clan_activity.collect_daily_report(start + timedelta(hours=2))
    clan_activity.collect_daily_report(start + timedelta(hours=3))
    assert ClanActivitySnapshot.query.count() == 6
    assert ClanActivityInterval.query.count() == 2
    assert ClanActivityReport.query.count() == 1
    db.session.rollback()

    response = client.get(url, headers=headers)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "private, no-store"
    window = response.json["latest"]["windows"]["7"]
    assert response.json["latest"]["linked_members"] == 1
    assert response.json["latest"]["unlinked_accounts"] == 1
    assert response.json["latest"]["fresh_snapshots"] == 3
    assert window["active_members"] == 1
    assert window["activity"]["skills"] == [{"metric": "runecrafting", "members": 1, "gain": 60}]
    assert client.get(url + "?compare=quarter", headers=headers).status_code == 200
    assert client.get(url + "?compare=bogus", headers=headers).status_code == 400
    assert client.get(url).status_code == 401
    for header, value in [
        ("X-Clan-Activity-Key", "test-api"),
        ("X-Staff-Discord-Id", ""),
        ("X-Staff-Discord-Id", "member"),
        ("X-Staff-Discord-Id", "former"),
    ]:
        assert client.get(url, headers={**headers, header: value}).status_code == 403
    db.session.rollback()

    # A relink establishes a baseline for the new owner. The old owner's gain stays
    # attributed to them even after the clan roster row changes.
    alt.user_id = member.id
    db.session.commit()
    payload = [wom_snapshot(2, start + timedelta(hours=4), 120)]
    clan_activity.collect_daily_report(start + timedelta(hours=5))
    assert ClanActivityInterval.query.count() == 2
    window = client.get(url, headers=headers).json["latest"]["windows"]["7"]
    assert [(row["rsn"], row["gains"]["skills"][0]["gain"]) for row in window["members"]] == [("Staff", 60)]
    db.session.rollback()

    payload[:] = [wom_snapshot(3, start, 150)]
    with pytest.raises(WomError, match="active clan roster"):
        clan_activity.collect_daily_report(start + timedelta(hours=6))
    monkeypatch.delenv("CLAN_ACTIVITY_API_KEY")
    assert client.get(url, headers=headers).status_code == 403


def test_monthly_gains_dedupe_people_and_count_all_comparable_accounts():
    from services.clan_efficiency import summarize_month

    start, end = midnight(date(2026, 11, 1)), midnight(date(2026, 12, 1))

    def row(player, xp=5):
        return {
            "player": {"id": player}, "startDate": start.isoformat(),
            "endDate": (end - timedelta(days=1)).isoformat(),
            "data": [
                {"metric": "ehp", "start": 1, "end": 2.25, "gained": 1.25},
                {"metric": "ehb", "start": 5, "end": 4, "gained": -1},
                {"metric": "attack", "start": 10, "end": 10 + xp, "gained": xp},
                {"metric": "yama", "start": -1, "end": 10, "gained": 10},
            ],
        }

    links = {str(i): {"member_id": str(i // 2)} for i in range(5)}
    joined = {i: start for i in range(6)}
    joined[3] = start + timedelta(hours=1)
    outside = {**row(4), "endDate": end.isoformat()}
    data = summarize_month([row(0), row(1), row(2, 0), row(3), outside, row(5)], joined, links, start, end)
    assert data["comparable_accounts"] == 4
    assert data["active_members"] == 1
    assert data["ehp"] == 5 and data["ehb"] == 0
    assert summarize_month([row(5)], joined, links, start, end)["active_members"] is None
    assert summarize_month([], joined, links, start, end)["ehp"] is None
    with pytest.raises(WomError):
        summarize_month([row(0), row(0)], joined, links, start, end)


def test_monthly_backfill_resumes_closes_partial_and_serves_staff(client, monkeypatch):
    from services import clan_efficiency as efficiency

    first = "2026-08-20T00:00:00Z"
    calls = []

    def fetch(path="", params=None):
        if not path:
            return {"createdAt": first, "memberships": [{"playerId": 1, "clientSyncJoinedAt": first}]}
        start = datetime.fromisoformat(params["startDate"])
        calls.append(start.month)
        if len(calls) == 2:
            raise WomError("interrupted")
        return [{
            "player": {"id": 1}, "startDate": start.isoformat(),
            "endDate": (start + timedelta(days=1)).isoformat(),
            "data": [{"metric": key, "start": 0, "end": start.month, "gained": start.month}
                     for key in ("ehp", "ehb", "attack")],
        }]

    monkeypatch.setattr(efficiency, "fetch_activity_group", fetch)
    monkeypatch.setattr(efficiency.time, "sleep", lambda _: None)
    links = {"1": {"member_id": "owner"}}
    with pytest.raises(WomError):
        efficiency.collect_months(links, date(2026, 12, 20))
    efficiency.collect_months(links, date(2026, 12, 20))
    efficiency.collect_months(links, date(2026, 12, 20))
    assert calls == [12, 11, 11, 10, 9, 8]
    db.session.add_all([
        Users(discord_id="staff", runescape_name="Staff", is_admin=True),
        ClanActivityReport(report_date=date(2026, 12, 20), collected_at=midnight(date(2026, 12, 20)),
                           roster_count=1, fresh_snapshots=1, windows={},
                           member_roster={"members": {}, "links": {}, "unlinked_accounts": 0}),
    ])
    db.session.commit()
    headers = {"X-API-Key": "test-api", "X-Clan-Activity-Key": "test-activity", "X-Staff-Discord-Id": "staff"}
    result = client.get("/clan/activity", headers=headers).json["monthly"]
    assert [r["average"] for r in result] == [None, None, None, 20, None]
    assert result[-1]["end_exclusive"] == "2026-12-20"
    assert result[-1]["partial"] and result[0]["partial"]
    db.session.rollback()
    with monkeypatch.context() as patch:
        patch.setattr(efficiency, "fetch_activity_group", lambda path="", params=None: [] if path else fetch())
        with pytest.raises(WomError, match="No comparable gains"):
            efficiency.collect_months(links, date(2027, 1, 1))
    assert efficiency.monthly_history()[-1]["partial"]
    db.session.rollback()
    efficiency.collect_months(links, date(2027, 1, 1))
    assert calls[-1] == 12
    assert efficiency.monthly_history()[-1]["average"] == 22
