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


def ranking_row(player, start, ehp, ehb, xp):
    return {
        "player": {"id": player},
        "startDate": start.isoformat(),
        "endDate": (start + timedelta(hours=1)).isoformat(),
        "data": [
            {"metric": metric, "start": 10, "end": 10 + delta, "gained": delta}
            for metric, delta in [("ehp", ehp), ("ehb", ehb), ("attack", xp)]
        ],
    }


def test_rankings_filter_and_combine_before_ranking():
    from services.clan_rankings import member_scores

    start = midnight(date(2026, 11, 1))
    end = start + timedelta(days=30)
    rows = [
        ranking_row(1, start, 5, 0, 70), ranking_row(2, start, 3, 2, 40),
        ranking_row(3, start, 7, 3, 10), ranking_row(4, start, 3, -1, 1),
        ranking_row(5, start, 60, 80, 0),  # efficiency alone
        ranking_row(6, start, 40, 20, 99),  # unlinked
        ranking_row(7, start, 90, 90, 99),  # pre-join
        ranking_row(8, end, 90, 90, 99),  # outside cutoff
        ranking_row(9, start, 10, 10, 50),  # no EHB measurement
    ]
    rows[-1]["data"][1]["start"] = -1
    joined = {i: start for i in range(1, 10)}
    joined[7] = end
    links = {str(i): {"member_id": str(i)} for i in joined if i != 6}
    links["2"] = links["1"]
    scores, gains, unlinked = member_scores(rows, joined, links, start, end)
    assert unlinked == 1 and set(scores) == {"1", "3", "4"}
    assert gains["1"]["attack"] == 110
    assert scores["1"]["rank"] == {"total": 1, "ehp": 1, "ehb": 2}
    assert scores["3"]["rank"] == {"total": 1, "ehp": 2, "ehb": 1}
    assert scores["4"]["rank"]["total"] == 3 and scores["4"]["ehb"] == 0


def test_rankings_match_windows_and_survive_interrupted_refresh(client, monkeypatch):
    from services import clan_rankings

    day = midnight(date(2027, 1, 2))
    start = day - timedelta(days=300)
    group = (start, {i: start for i in range(1, 13)})
    db.session.add_all([
        Users(discord_id="staff", runescape_name="Staff", is_admin=True),
        Users(discord_id="nonstaff", runescape_name="Member", is_admin=False),
    ])
    for i in group[1]:
        db.session.add(Users(discord_id=str(i), runescape_name=f"Player{i}", is_active=True))
        db.session.flush()
        owner = Users.query.filter_by(discord_id=str(i)).one()
        db.session.add(ClanAccount(wom_player_id=i, user_id=owner.id, rsn=owner.runescape_name, role="iron"))
    db.session.commit()
    snapshots = [wom_snapshot(i, day, 100) for i in group[1]]
    monkeypatch.setattr(clan_activity, "fetch_group_bulk_hiscores", lambda: snapshots)
    collection = clan_activity.collect_daily_report(day)
    assert collection.categories["runecrafting"] == "skills"
    calls = set()

    def fetch(lo, hi):
        days, offset = (hi - lo).days, (day - hi).days
        calls.add((days, offset))
        result = []
        for i in group[1]:
            if offset == 90 and i == 12:
                continue
            row = ranking_row(i, lo, i if not offset else 13 - i, 0, days)
            row["data"][-1]["metric"] = "runecrafting"
            result.append(row)
        return result

    monkeypatch.setattr(clan_rankings, "bulk_gains", fetch)
    clan_rankings.collect_rankings(collection, group)
    assert calls == {(d, offset) for d in (30, 60, 90) for offset in (0, 30, 60, 90)}
    headers = {"X-API-Key": "test-api", "X-Clan-Activity-Key": "test-activity", "X-Staff-Discord-Id": "staff"}
    url = "/clan/activity"
    response = client.get(url, headers=headers)
    rankings = response.json["rankings"]
    assert rankings["through"] == "2027-01-01"
    for days in (30, 60, 90):
        window = rankings["windows"][str(days)]
        assert window["top_ten_share"] == {"total": 96.2, "ehp": 96.2, "ehb": None}
        first = window["rows"][0]
        assert first["name"] == "Player12" and first["rank"]["total"] == 1
        assert first["previous"]["30"]["total"] == 12
        assert first["previous"]["90"] is None
        assert first["gains"]["skills"] == [{"metric": "runecrafting", "gain": days}]
        assert "member_id" not in first
    assert response.headers["Cache-Control"] == "private, no-store"
    denied = client.get(url, headers={**headers, "X-Staff-Discord-Id": "nonstaff"})
    assert denied.status_code == 403 and "rankings" not in denied.json
    db.session.rollback()
    newer = clan_activity.collect_daily_report(day + timedelta(days=1))
    monkeypatch.setattr(clan_rankings, "bulk_gains", lambda lo, hi: [])
    with pytest.raises(WomError):
        clan_rankings.collect_rankings(newer, group)
    assert client.get(url, headers=headers).json["rankings"] == rankings


def test_rankings_reject_missing_efficiency_and_retry_partial_reads(monkeypatch):
    from helper import wise_old_man as wom
    from services.clan_rankings import member_scores

    start = midnight(date(2026, 11, 1))
    row = ranking_row(1, start, 1, 1, 1)
    row["data"].pop(0)
    with pytest.raises(WomError, match="Missing efficiency"):
        member_scores([row], {1: start}, {}, start, start + timedelta(days=2))

    calls = []

    def fetch(url, **kwargs):
        calls.append((url, kwargs))
        if len(calls) == 1:
            raise wom.requests.exceptions.ChunkedEncodingError()
        response = wom.requests.Response()
        response.status_code = 200
        response._content = b"[]"
        return response

    monkeypatch.setenv("WOM_GROUP_ID", "123")
    monkeypatch.setattr(wom.requests, "get", fetch)
    monkeypatch.setattr(wom.time, "sleep", lambda _: None)
    assert wom.fetch_activity_group("/bulk-gained", {"startDate": start.isoformat()}) == []
    assert len(calls) == 2 and calls[0] == calls[1]


def test_rebuild_existing_months_without_rewriting_chart_or_daily_history(client, monkeypatch):
    from services import clan_efficiency as efficiency
    from services.clan_activity import DailyCollection
    from models.clan_activity import ClanActivityMonth, ClanActivityMonthEvidence

    day = date(2027, 1, 1)
    created = midnight(date(2026, 7, 1))
    roster = {
        "members": {n: {"rsn": n, "joined_on": None} for n in ("a", "b", "c")},
        "links": {str(i): {"member_id": owner} for i, owner in enumerate(("a", "a", "b", "c"), 1)},
        "unlinked_accounts": 1,
    }
    group = (created, {1: created, 2: created, 3: created, 4: midnight(date(2026, 12, 4)), 5: created})
    collection = DailyCollection(midnight(day), roster, {"attack": "skills", "chambers_of_xeric": "bosses"})
    db.session.add(ClanActivityMonth(month=date(2026, 12, 1), start_at=midnight(date(2026, 12, 1)),
                                     end_at=midnight(day), comparable_accounts=3, eligible_accounts=5,
                                     active_members=2, ehp=99, ehb=20))
    db.session.commit()
    calls = []

    def fetch(start, end):
        calls.append(start)
        rows = []
        for player in (1, 2, 3, 4, 5):
            xp = 0 if player == 3 and start.month == 12 else 10
            row = ranking_row(player, start, 1, 2, xp)
            row["endDate"] = (end - timedelta(hours=3)).isoformat()
            if player == 2:
                row["data"][-1]["metric"] = "chambers_of_xeric"
            rows.append(row)
        return rows

    monkeypatch.setattr(efficiency, "bulk_gains", fetch)
    for _ in range(2):
        efficiency.collect_months(roster["links"], day, group, collection)
    assert len(calls) == 6
    assert efficiency.monthly_history()[-1]["ehp"] == 99
    assert not ClanActivityReport.query.count() and not ClanActivityInterval.query.count()
    result = build_comparison("month", day, day, day)
    current = result["current"]
    assert result["source"] == "wom"
    assert current["linked_members"] == 3 and current["observed_members"] == 2
    assert current["active_members"] == 1 and current["unlinked_accounts"] == 1
    assert current["categories"]["skills"] == current["categories"]["raids"] == 1
    assert current["retention"] == {"eligible": 2, "retained": 1}
    assert all(row["weeks"] is None and row["last_gain_at"] is None for row in result["members"])
    quarter = build_comparison("quarter", day, day, day)
    assert quarter["current"]["active_members"] == 2
    assert quarter["active_months"] == [0, 1, 1]
    assert quarter["current"]["retention"] == {"eligible": 2, "retained": 2}
    assert not build_comparison("annual", day, day, day)["current"]["complete"]
    ClanActivityMonthEvidence.query.filter_by(month=date(2026, 11, 1)).delete()
    assert build_comparison("quarter", day, day, day)["current"]["active_members"] is None
    assert build_comparison("month", day, day, day)["current"]["retention"] is None


def test_bootstrap_stops_per_window_and_matches_ytd_cutoffs(client, monkeypatch):
    from services import clan_backfill
    from services.clan_activity import DailyCollection

    day = date(2027, 1, 9)
    start = midnight(date(2024, 1, 1))
    group = (start, {1: start})
    roster = {"members": {"a": {"rsn": "A", "joined_on": None}},
              "links": {"1": {"member_id": "a"}}, "unlinked_accounts": 0}
    collection = DailyCollection(midnight(day), roster, {"attack": "skills"})
    for when in (day - timedelta(days=7), day):
        db.session.add(ClanActivityReport(report_date=when, collected_at=midnight(when),
                                         roster_count=1, fresh_snapshots=1,
                                         windows={"7": {"active_members": 0}}, member_roster=roster))
    db.session.commit()
    calls = []

    def fetch(lo, hi):
        calls.append((lo, hi))
        row = ranking_row(1, lo, 2, 1, 10)
        row["endDate"] = (hi - timedelta(hours=1)).isoformat()
        return [row]

    monkeypatch.setattr(clan_backfill, "bulk_gains", fetch)
    clan_backfill.bootstrap_windows(collection, group)
    assert calls == [(midnight(day) - timedelta(days=30), midnight(day))]
    windows = db.session.get(ClanActivityReport, day).windows
    assert windows["7"] == {"active_members": 0}
    assert windows["30"]["reconstructed_through"] == "2027-01-08"
    assert windows["30"]["active_members"] == 1
    db.session.rollback()
    clan_backfill.aligned_months(collection, group)
    lo, hi = midnight(date(2027, 1, 1)), midnight(day)
    with db.session.begin():
        clan_backfill.save_month(fetch(lo, hi), group[1], collection, lo, hi)
    assert {end.date() for _, end in calls[1:]} == {day.replace(year=y) for y in (2025, 2026, 2027)}
    result = build_comparison("ytd", day, day, day)
    assert result["current"]["retention"] == {"eligible": 1, "retained": 1}
    assert result["prior"]["retention"] == {"eligible": 1, "retained": 1}
    assert not build_comparison("ytd", day + timedelta(days=1), day, day)["current"]["complete"]


def test_complete_recorded_periods_take_precedence_over_wom(client):
    from models.clan_activity import ClanActivityMonthEvidence

    day = date(2027, 1, 2)
    owner = {"rsn": "Main", "joined_on": None}
    for first, last in [(date(2026, 11, 1), date(2026, 11, 30)), (date(2026, 12, 1), date(2026, 12, 31))]:
        for stamp in (first, last):
            db.session.add(ClanActivityReport(
                report_date=stamp, collected_at=midnight(stamp), roster_count=1, fresh_snapshots=1, windows={},
                member_roster={"members": {"a": owner}, "links": {}, "unlinked_accounts": 0},
            ))
        db.session.add(ClanActivityInterval(
            player_id=1, member_id="a", previous_at=midnight(first), observed_at=midnight(last),
            gains={"skills:attack": 4},
        ))
        db.session.add(ClanActivityMonthEvidence(
            month=first, aligned_ytd=False, start_at=midnight(first), end_at=midnight(last + timedelta(days=1)),
            data={"members": {"a": {**owner, "first": first.isoformat()}}, "unlinked": 0,
                  "pairs": [["a", midnight(first).isoformat(), midnight(last).isoformat(), {}]]},
        ))
    db.session.commit()
    result = build_comparison("month", day, date(2026, 11, 1), date(2026, 12, 31))
    assert result["source"] == "daily" and result["current"]["active_members"] == 1
    assert result["members"][0]["weeks"] == 1 and result["movement_available"]


def test_trend_backfill_resumes_preserves_zeroes_and_never_fills_later_gaps(client, monkeypatch):
    from services import clan_backfill
    from services.clan_activity import DailyCollection
    from models.clan_activity import ClanActivityTrendEstimate

    day = datetime.now(timezone.utc).date()
    baseline = day - timedelta(days=2)
    created = midnight(day - timedelta(days=70))
    group = (created, {i: created for i in range(1, 5)})
    roster = {"members": {"a": {"rsn": "A", "joined_on": None}},
              "links": {str(i): {"member_id": "a"} for i in (1, 2)}, "unlinked_accounts": 2}
    # PostgreSQL may return the same instant in a timezone west of UTC.
    collected = midnight(day).astimezone(timezone(timedelta(hours=-5)))
    collection = DailyCollection(collected, roster, {"attack": "skills"})
    for stamp in (baseline, day):
        db.session.add(ClanActivityReport(
            report_date=stamp, collected_at=midnight(stamp), roster_count=4, fresh_snapshots=4,
            windows={"7": {"active_members": 0}, "30": {"active_members": None}}, member_roster=roster,
        ))
    db.session.add(Users(discord_id="staff", runescape_name="Staff", is_admin=True))
    db.session.commit()
    calls = []

    def fetch(lo, hi):
        calls.append((hi.date(), (hi - lo).days))
        if len(calls) == 3:
            raise WomError("interrupted")
        if hi.date() == day - timedelta(days=4):
            return [ranking_row(3, lo, 1, 1, 10)]
        return [ranking_row(i, lo, 1, 2, 0 if i < 3 and (hi - lo).days == 7 else 5) for i in group[1]]

    monkeypatch.setattr(clan_backfill, "bulk_gains", fetch)
    with pytest.raises(WomError, match="interrupted"):
        clan_backfill.bootstrap_trend(collection, group)
    clan_backfill.bootstrap_trend(collection, group)
    clan_backfill.bootstrap_trend(collection, group)
    assert len(calls) == 56 and len(set(calls)) == 55
    assert ClanActivityTrendEstimate.query.count() == 55 and ClanActivityReport.query.count() == 2
    assert (baseline, 7) not in calls
    headers = {"X-API-Key": "test-api", "X-Clan-Activity-Key": "test-activity", "X-Staff-Discord-Id": "staff"}
    history = client.get("/clan/activity", headers=headers).json["history"]
    assert len(history) == 28
    assert history[-2]["date"] == baseline.isoformat()
    assert history[-2]["active_7"] == 0 and not history[-2]["estimated_7"]
    assert history[-2]["active_30"] == 1 and history[-2]["estimated_30"]
    assert history[0]["active_7"] == 0 and history[0]["active_30"] == 1
    assert history[0]["estimated_7"] and history[0]["date"] == (day - timedelta(days=29)).isoformat()
