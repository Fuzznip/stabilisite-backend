"""
Raid Forever (event type 'raids'): clear dedupe, party bonus, drops, bounty,
roster scaling, whitelist and endpoints.

conftest.py drops the new_stability schema in whatever database DATABASE_URL
points at, so this file refuses to run unless that is a *_test database:

    DATABASE_URL=localhost:5432/stability_test .venv/bin/python -m pytest tests/test_raids.py -v
"""
import os
import random
import uuid
from datetime import datetime, timedelta, timezone

import pytest

if not os.getenv("DATABASE_URL", "").endswith("_test"):
    pytest.exit("Point DATABASE_URL at a *_test database; conftest drops new_stability.", returncode=1)

from app import app, db
from event_handlers.event_handler import EventSubmission
from event_handlers.raids.handler import raids_handler
from models.models import Users
from models.new_events import (
    Event, RaidBountyWindow, RaidClear, RaidClearCredit, RaidDrop, RaidDropRule, Team, TeamMember,
    Trigger,
)
from services import raids_rules as rules
from services import raids_service
from services.triggers import triggers_for_events

NOW = datetime.now(timezone.utc)


# ── Pure rules ────────────────────────────────────────────────────────────────

def test_party_bonus_tiers():
    assert [rules.party_bonus(n) for n in range(1, 8)] == [0, 0, 3, 3, 4, 4, 4]
    assert [rules.party_tier(n) for n in (1, 2, 3, 4, 5, 8)] == ['1-2', '1-2', '3-4', '3-4', '5+', '5+']


def test_normalize_rsn_folds_separators_and_nbsp():
    assert rules.normalize_rsn("Foo Bar_Baz-Qux ") == "foo bar baz qux"
    assert rules.party_names(["A b", "a_b"], "Zed") == ["a b", "zed"]
    assert rules.party_names([], "Solo Guy") == ["solo guy"]


def test_bounty_schedule_is_even_and_never_repeats():
    for seed in range(500):
        sched = rules.bounty_schedule(rules.RAID_KEYS, 12, random.Random(seed))
        assert all(a != b for a, b in zip(sched, sched[1:])), sched
        assert all(sched.count(k) == 3 for k in rules.RAID_KEYS), sched
    # Not one fixed order: different seeds give different rotations.
    assert len({tuple(rules.bounty_schedule(rules.RAID_KEYS, 12, random.Random(s))) for s in range(20)}) > 1


def test_bounty_windows_cover_the_event():
    start = datetime(2026, 12, 11, 5, tzinfo=timezone.utc)
    end = start + timedelta(hours=71, minutes=59)
    windows = rules.bounty_windows(start, end, rules.RAID_KEYS, random.Random(1))
    assert len(windows) == 12
    assert windows[0][0] == start and windows[-1][1] == end
    assert all(a[1] == b[0] for a, b in zip(windows, windows[1:]))


def test_roster_scaling():
    assert rules.scaled(1000, 10, 8) == 800
    assert rules.scaled(1000, 8, 8) == 1000
    assert rules.scaled(1000, 0, 8) == 1000


# ── Database fixtures ─────────────────────────────────────────────────────────

@pytest.fixture(scope="module", autouse=True)
def tables():
    with app.app_context():
        db.create_all()
    yield
    with app.app_context():
        db.session.remove()
        db.drop_all()


@pytest.fixture
def ctx():
    with app.app_context():
        yield
        db.session.rollback()
        Event.query.delete()
        Users.query.delete()
        db.session.commit()


def make_user(rsn, alts=None):
    user = Users(id=uuid.uuid4(), discord_id=str(uuid.uuid4().int)[:18], runescape_name=rsn,
                 alt_names=alts or [], is_member=True, is_active=True, rank='Member')
    db.session.add(user)
    db.session.commit()
    return user


@pytest.fixture
def world(ctx):
    """A running raids event: Team A has 5 players, Team B has 4."""
    event = Event(name="Raid Forever test", type='raids', thread_id="thread-1",
                  start_date=NOW - timedelta(hours=1), end_date=NOW + timedelta(days=2))
    db.session.add(event)
    db.session.commit()
    raids_service.build_rules(event.id)
    raids_service.build_schedule(event, seed=7)

    a_names = ["Alpha One", "Alpha Two", "Alpha Three", "Alpha Four", "Alpha Five"]
    b_names = ["Bravo One", "Bravo Two", "Bravo Three", "Bravo Four"]
    users = {n: make_user(n) for n in a_names + b_names}
    teams = {}
    for name, members in (("Team A", a_names), ("Team B", b_names)):
        team = Team(event_id=event.id, name=name, points=0)
        db.session.add(team)
        db.session.flush()
        for m in members:
            db.session.add(TeamMember(team_id=team.id, user_id=users[m].id))
        teams[name] = team
    db.session.commit()
    return event, teams, users


def feature(event, raid):
    """Make `raid` the featured raid for a window covering now."""
    RaidBountyWindow.query.filter_by(event_id=event.id).delete()
    db.session.add(RaidBountyWindow(event_id=event.id, sequence=0, raid=raid,
                                    starts_at=NOW - timedelta(hours=1), ends_at=NOW + timedelta(hours=5)))
    db.session.commit()


def kc(rsn, boss, party, request_id=None):
    return raids_handler(EventSubmission(
        rsn=rsn, id=None, trigger=boss, source=boss, quantity=1, totalValue=0, img_path=None,
        type="KC", request_id=request_id or str(uuid.uuid4()), party=party,
    ))


def loot(rsn, item, party=None, type="LOOT", source="Theatre of Blood", request_id=None):
    return raids_handler(EventSubmission(
        rsn=rsn, id=None, trigger=item, source=source, quantity=1, totalValue=1, img_path="https://x.invalid/a.png",
        type=type, request_id=request_id or str(uuid.uuid4()), party=party,
    ))


def team_row(event, team):
    return next(s for s in raids_service.standings(event.id)['standings'] if s['team_id'] == str(team.id))


# ── Clears ────────────────────────────────────────────────────────────────────

def test_party_kcs_fold_into_one_clear_and_credit_players_without_dink(world):
    event, teams, _ = world
    party = ["Alpha One", "Alpha Two", "Alpha Three"]
    # Only two of the three run Dink.
    kc("Alpha One", "Theatre of Blood", party)
    kc("Alpha Two", "Theatre of Blood", party)

    assert RaidClear.query.filter_by(event_id=event.id).count() == 1
    assert RaidClearCredit.query.count() == 3

    row = team_row(event, teams["Team A"])
    tob = row['raids']['tob']
    assert tob['clears'] == 3
    assert tob['kc_points'] == 3 * 9
    assert tob['bonus_points'] == 3 * 3      # three teammates → +3 each
    assert tob['tiers'] == {'1-2': 0, '3-4': 3, '5+': 0}


def test_mixed_party_scores_each_team_at_its_own_tier(world):
    event, teams, _ = world
    party = ["Alpha One", "Alpha Two", "Alpha Three", "Alpha Four", "Alpha Five", "Bravo One", "Bravo Two"]
    kc("Bravo One", "Theatre of Blood: Hard Mode", party)

    a = team_row(event, teams["Team A"])['raids']['tob']
    b = team_row(event, teams["Team B"])['raids']['tob']
    assert (a['clears'], a['kc_points'], a['bonus_points']) == (5, 5 * 13, 5 * 4)
    assert (b['clears'], b['kc_points'], b['bonus_points']) == (2, 2 * 13, 0)


def test_party_lists_merge_when_they_disagree(world):
    event, teams, _ = world
    kc("Alpha One", "Chambers of Xeric", ["Alpha One", "Alpha Two"])
    kc("Alpha Two", "Chambers of Xeric", ["Alpha Two", "Alpha Three"])
    clear = RaidClear.query.filter_by(event_id=event.id).one()
    assert sorted(clear.party) == ["alpha one", "alpha three", "alpha two"]
    assert team_row(event, teams["Team A"])['raids']['cox']['bonus_points'] == 3 * 3


def test_partyless_kcs_before_the_full_party_fold_into_one_clear(world):
    """Live CoX: two members' Dink sent no party and landed first as solo
    clears; the full-party KC 100ms later must absorb both."""
    event, teams, _ = world
    kc("Alpha One", "Chambers of Xeric", [])
    kc("Alpha Two", "Chambers of Xeric", [])
    assert RaidClear.query.filter_by(event_id=event.id).count() == 1   # same team, seconds apart
    kc("Alpha Three", "Chambers of Xeric", ["Alpha One", "Alpha Two", "Alpha Three"])
    kc("Alpha One", "Chambers of Xeric", [])   # a late party-less KC joins too

    clear = RaidClear.query.filter_by(event_id=event.id).one()
    assert sorted(clear.party) == ["alpha one", "alpha three", "alpha two"]
    assert RaidClearCredit.query.filter_by(clear_id=clear.id).count() == 3
    row = team_row(event, teams["Team A"])['raids']['cox']
    assert row['clears'] == 3                 # one clear, credited to 3 players
    assert row['bonus_points'] == 3 * 3


def test_partyless_teammates_seconds_apart_are_one_clear(world):
    event, teams, _ = world
    feature(event, 'cox')
    kc("Alpha One", "Chambers of Xeric", [])
    kc("Alpha Two", "Chambers of Xeric", [])
    kc("Alpha Three", "Chambers of Xeric", [])
    kc("Bravo One", "Chambers of Xeric", [])   # other team: its own clear
    assert RaidClear.query.filter_by(event_id=event.id).count() == 2
    cox = team_row(event, teams["Team A"])['raids']['cox']
    assert cox['clears'] == 3
    assert cox['bonus_points'] == 9
    loot("Alpha Two", "Dragon claws", [], source="Chambers of Xeric")
    assert team_row(event, teams["Team A"])['raids']['cox']['bounty_points'] == 100


def test_unknown_alt_is_learned_from_discord_id(world):
    """A rostered player on an unsaved alt resolves by Discord id; the alt is
    saved and credited, and teammates' party lists naming it count too."""
    event, teams, users = world
    me = users["Alpha One"]
    raids_handler(EventSubmission(
        rsn="Alpha Alt", id=me.discord_id, trigger="Theatre of Blood", source="Theatre of Blood",
        quantity=1, totalValue=0, img_path=None, type="KC", request_id=str(uuid.uuid4()),
        party=["Alpha Alt", "Alpha Two", "Alpha Three"],
    ))
    db.session.refresh(me)
    assert "Alpha Alt" in me.alt_names
    tob = team_row(event, teams["Team A"])['raids']['tob']
    assert tob['clears'] == 3
    kc("Alpha Four", "Theatre of Blood: Hard Mode", ["Alpha Alt", "Alpha Four"])
    assert team_row(event, teams["Team A"])['raids']['tob']['clears'] == 5


def test_previous_names_credit_but_never_beat_a_current_name(ctx):
    event = Event(name="prev", type='raids', start_date=NOW - timedelta(hours=1), end_date=NOW + timedelta(days=1))
    db.session.add(event)
    db.session.commit()
    raids_service.build_rules(event.id)
    old = make_user("Renamed Now")
    old.previous_names = ["Shared Name", "Old Name"]
    other = make_user("Shared Name")
    team = Team(event_id=event.id, name="T", points=0)
    db.session.add(team)
    db.session.flush()
    db.session.add_all([TeamMember(team_id=team.id, user_id=old.id), TeamMember(team_id=team.id, user_id=other.id)])
    db.session.commit()
    index = raids_service.roster_index(event.id)
    assert index["old name"][0] == old.id
    assert index["shared name"][0] == other.id


def test_separate_parties_make_separate_clears(world):
    event, _, _ = world
    kc("Alpha One", "Chambers of Xeric", ["Alpha One", "Alpha Two"])
    kc("Bravo One", "Chambers of Xeric", ["Bravo One", "Bravo Two"])
    assert RaidClear.query.filter_by(event_id=event.id).count() == 2


def test_modes_are_separate_and_unscored_modes_ignored(world):
    event, teams, _ = world
    kc("Alpha One", "Chambers of Xeric Challenge Mode", ["Alpha One"])
    kc("Alpha One", "Tombs of Amascut", ["Alpha One"])          # normal ToA scores nothing
    kc("Alpha One", "Tombs of Amascut: Expert Mode", ["Alpha One"])
    row = team_row(event, teams["Team A"])
    assert row['raids']['cox']['kc_points'] == 17
    assert row['raids']['toa']['kc_points'] == 13
    assert RaidClear.query.filter_by(event_id=event.id).count() == 2


def test_manual_kc_without_party_is_ignored(world):
    event, _, _ = world
    kc("Alpha One", "Theatre of Blood", None)
    assert RaidClear.query.filter_by(event_id=event.id).count() == 0


def test_empty_party_counts_as_solo(world):
    event, teams, _ = world
    kc("Alpha One", "Fractured Archive", [])
    assert team_row(event, teams["Team A"])['raids']['tfa']['kc_points'] == 11


def test_replayed_kc_scores_once(world):
    event, _, _ = world
    rid = str(uuid.uuid4())
    kc("Alpha One", "Theatre of Blood", ["Alpha One"], request_id=rid)
    kc("Alpha One", "Theatre of Blood", ["Alpha One"], request_id=rid)
    assert RaidClearCredit.query.count() == 1


def test_alt_names_in_party_credit_the_main(ctx):
    event = Event(name="alts", type='raids', start_date=NOW - timedelta(hours=1), end_date=NOW + timedelta(days=1))
    db.session.add(event)
    db.session.commit()
    raids_service.build_rules(event.id)
    main = make_user("Main Name", alts=["Alt Name"])
    team = Team(event_id=event.id, name="T", points=0)
    db.session.add(team)
    db.session.flush()
    db.session.add(TeamMember(team_id=team.id, user_id=main.id))
    db.session.commit()
    kc("Someone Else", "Theatre of Blood", ["Someone Else", "Alt_Name"])
    credit = RaidClearCredit.query.one()
    assert credit.user_id == main.id


# ── Drops and bounty ──────────────────────────────────────────────────────────

def test_drop_scores_for_recipients_team(world):
    event, teams, _ = world
    feature(event, 'cox')
    loot("Alpha One", "Avernic defender hilt", ["Alpha One"])
    loot("Bravo One", "Scythe of vitur (uncharged)", ["Bravo One"])
    assert team_row(event, teams["Team A"])['raids']['tob']['drop_points'] == 200
    assert team_row(event, teams["Team B"])['raids']['tob']['drop_points'] == 600
    assert RaidDrop.query.filter(RaidDrop.bounty_window_id.isnot(None)).count() == 0


def test_kits_and_unlisted_items_score_nothing(world):
    event, _, _ = world
    loot("Alpha One", "Holy ornament kit", ["Alpha One"])
    loot("Alpha One", "Cabbage", ["Alpha One"])
    assert RaidDrop.query.count() == 0


def test_bounty_first_featured_purple_with_three_teammates(world):
    event, teams, _ = world
    feature(event, 'tob')
    party = ["Alpha One", "Alpha Two", "Alpha Three", "Bravo One"]
    notes = loot("Alpha One", "Ghrazi rapier", party)
    loot("Alpha Two", "Justiciar faceguard", party)   # second purple: no second bounty

    tob = team_row(event, teams["Team A"])['raids']['tob']
    assert tob['drop_points'] == 400
    assert tob['bounty_points'] == 100
    assert notes and "bounty" in notes[0].description

    # Team B can still claim the same window.
    loot("Bravo One", "Ghrazi rapier", ["Bravo One", "Bravo Two", "Bravo Three"])
    assert team_row(event, teams["Team B"])['raids']['tob']['bounty_points'] == 100


def test_no_bounty_with_two_teammates_or_wrong_raid(world):
    event, teams, _ = world
    feature(event, 'tob')
    loot("Alpha One", "Ghrazi rapier", ["Alpha One", "Alpha Two", "Bravo One", "Bravo Two"])
    loot("Alpha Three", "Twisted bow", ["Alpha Three", "Alpha Four", "Alpha Five"], source="Chambers of Xeric")
    row = team_row(event, teams["Team A"])
    assert row['totals']['bounty_points'] == 0
    assert row['totals']['drop_points'] == 800


def test_bounty_uses_the_clear_when_loot_has_no_party(world):
    event, teams, _ = world
    feature(event, 'cox')
    party = ["Alpha One", "Alpha Two", "Alpha Three", "Bravo One"]
    kc("Alpha One", "Chambers of Xeric Challenge Mode", [])
    kc("Alpha Two", "Chambers of Xeric Challenge Mode", party)
    notes = loot("Alpha One", "Dragon claws", [], source="Chambers of Xeric")
    assert team_row(event, teams["Team A"])['raids']['cox']['bounty_points'] == 100
    assert notes and "bounty" in notes[0].description


def test_bounty_awarded_when_the_full_party_kc_arrives_after_the_loot(world):
    event, teams, _ = world
    feature(event, 'cox')
    kc("Alpha One", "Chambers of Xeric", [])
    loot("Alpha One", "Dragon claws", [], source="Chambers of Xeric")
    assert team_row(event, teams["Team A"])['raids']['cox']['bounty_points'] == 0
    kc("Alpha Two", "Chambers of Xeric", ["Alpha One", "Alpha Two", "Alpha Three"])
    assert team_row(event, teams["Team A"])['raids']['cox']['bounty_points'] == 100
    # Only once per window.
    kc("Alpha Four", "Chambers of Xeric", ["Alpha One", "Alpha Four", "Alpha Five"])
    assert team_row(event, teams["Team A"])['raids']['cox']['bounty_points'] == 100


def test_pet_reported_twice_scores_once(world):
    event, teams, _ = world
    loot("Alpha One", "Olmlet", ["Alpha One"], source="Chambers of Xeric")
    loot("Alpha One", "Olmlet", None, type="PET", source="PET")
    assert team_row(event, teams["Team A"])['raids']['cox']['drop_points'] == 600


def test_replayed_drop_scores_once(world):
    event, teams, _ = world
    rid = str(uuid.uuid4())
    loot("Alpha One", "Ghrazi rapier", ["Alpha One"], request_id=rid)
    loot("Alpha One", "Ghrazi rapier", ["Alpha One"], request_id=rid)
    assert RaidDrop.query.count() == 1


# ── Standings, players, feed ──────────────────────────────────────────────────

def test_standings_scale_to_smallest_roster(world):
    event, teams, _ = world
    kc("Alpha One", "Fractured Archive", ["Alpha One"])          # 11 raw for A (5 players)
    kc("Bravo One", "Fractured Archive", ["Bravo One"])          # 11 raw for B (4 players)
    data = raids_service.standings(event.id)
    assert data['smallest_roster'] == 4
    a = team_row(event, teams["Team A"])
    b = team_row(event, teams["Team B"])
    assert (a['raw_points'], a['points']) == (11, round(11 * 4 / 5))
    assert (b['raw_points'], b['points']) == (11, 11)


def test_players_and_recent_feed(world):
    event, _, _ = world
    feature(event, 'tob')
    party = ["Alpha One", "Alpha Two", "Alpha Three"]
    kc("Alpha One", "Theatre of Blood", party)
    loot("Alpha Two", "Ghrazi rapier", party)

    players = {p['player_name']: p for p in raids_service.players(event.id)}
    assert players["Alpha Three"]['points'] == 9 + 3            # credited without Dink
    assert players["Alpha Two"]['points'] == 9 + 3 + 200 + 100
    assert players["Alpha Two"]['drops'][0]['bounty_points'] == 100
    assert players["Alpha One"]['avg_teammates'] == 3
    assert players["Bravo One"]['points'] == 0

    feed = raids_service.recent(event.id)
    kinds = sorted(e['kind'] for e in feed['items'])
    assert kinds == ['clear', 'drop']
    clear = next(e for e in feed['items'] if e['kind'] == 'clear')
    assert clear['players'] == ["Alpha One", "Alpha Three", "Alpha Two"]
    assert clear['points_each'] == 12


def test_whitelist_includes_raid_triggers(world):
    event, _, _ = world
    names = {t.name for t in triggers_for_events([event.id])}
    assert "Theatre of Blood: Hard Mode" in names
    assert "Tumeken's shadow (uncharged)" in names


def test_endpoints(world):
    event, _, _ = world
    client = app.test_client()
    assert client.get(f"/v2/events/{event.id}/raids/standings").status_code == 200
    assert client.get(f"/v2/events/{event.id}/raids/players").status_code == 200
    assert client.get(f"/v2/events/{event.id}/raids/recent").status_code == 200
    assert client.get(f"/v2/events/{event.id}/raids/config").status_code == 200
    bounties = client.get(f"/v2/events/{event.id}/raids/bounties").get_json()
    assert len(bounties['windows']) == 9   # 49 hours of event → 9 six-hour windows
    assert client.post(f"/v2/events/{event.id}/raids/setup").status_code == 409
    assert client.post(f"/v2/events/{event.id}/raids/schedule").status_code == 409   # already started


def test_drop_rule_can_be_repointed_to_another_trigger(world):
    event, _, users = world
    client = app.test_client()
    rule = (RaidDropRule.query.join(Trigger, Trigger.id == RaidDropRule.trigger_id)
            .filter(RaidDropRule.event_id == event.id, Trigger.name == "Ascension crossbows").one())
    other = Trigger(name="Ascension crossbow (test alias)", source=None, type='DROP')
    db.session.add(other)
    db.session.commit()

    res = client.put(f"/v2/raids/drop-rules/{rule.id}", json={"trigger_id": str(other.id)})
    assert res.status_code == 200
    assert res.get_json()['points'] == 200          # points untouched

    loot("Alpha One", "Ascension crossbow (test alias)", source="Fractured Archive")
    team_a = TeamMember.query.filter_by(user_id=users["Alpha One"].id).first().team_id
    assert next(s for s in raids_service.standings(event.id)['standings']
                if s['team_id'] == str(team_a))['raids']['tfa']['drop_points'] == 200

    taken = RaidDropRule.query.filter(RaidDropRule.event_id == event.id, RaidDropRule.id != rule.id).first()
    assert client.put(f"/v2/raids/drop-rules/{rule.id}",
                      json={"trigger_id": str(taken.trigger_id)}).status_code == 409
    assert client.put(f"/v2/raids/drop-rules/{rule.id}", json={}).status_code == 400
    assert client.put(f"/v2/raids/drop-rules/{rule.id}", json={"points": 250}).get_json()['points'] == 250
