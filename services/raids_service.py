"""Raid Forever: setting an event up, and reading its standings.

Scoring itself lives in event_handlers/raids/handler.py; the rules it applies
(point tiers, bounty, dedupe windows) are in services/raids_rules.py.

All totals are summed here at read time from the rule rows, so editing a rule's
points mid-event corrects every score already earned on it.
"""
import random
from collections import defaultdict

from app import db
from models.models import Users
from models.new_events import (
    RaidBountyWindow, RaidClear, RaidClearCredit, RaidDrop, RaidDropRule, RaidKcRule,
    Team, TeamMember, Trigger,
)
from services import raids_rules as rules
from services.triggers import get_or_create_trigger


# ── Setup ─────────────────────────────────────────────────────────────────────

def build_rules(event_id) -> tuple[int, int]:
    """Seed every KC mode and drop from raids_rules.RAIDS. Commits once."""
    kc_count = drop_count = 0
    for raid, spec in rules.RAIDS.items():
        for kc in spec['kc']:
            trigger = get_or_create_trigger(kc['trigger'], source=None, type='KC')
            db.session.add(RaidKcRule(event_id=event_id, raid=raid, mode=kc['mode'],
                                      trigger_id=trigger.id, points=kc['points']))
            kc_count += 1
        order = 0
        for points, names in spec['drops'].items():
            for name in names:
                trigger = get_or_create_trigger(name, source=None, type='DROP')
                db.session.add(RaidDropRule(event_id=event_id, raid=raid, trigger_id=trigger.id,
                                            points=points, display_order=order))
                order += 1
                drop_count += 1
    db.session.commit()
    return kc_count, drop_count


def build_schedule(event, seed: int | None = None) -> list[RaidBountyWindow]:
    """Replace the event's bounty windows with a fresh shuffled rotation."""
    RaidBountyWindow.query.filter_by(event_id=event.id).delete(synchronize_session=False)
    rng = random.Random(seed)
    windows = []
    for i, (starts, ends, raid) in enumerate(
        rules.bounty_windows(event.start_date, event.end_date, rules.RAID_KEYS, rng)
    ):
        window = RaidBountyWindow(event_id=event.id, sequence=i, raid=raid, starts_at=starts, ends_at=ends)
        db.session.add(window)
        windows.append(window)
    db.session.commit()
    return windows


def current_window(event_id, at):
    return (
        RaidBountyWindow.query
        .filter(RaidBountyWindow.event_id == event_id,
                RaidBountyWindow.starts_at <= at,
                RaidBountyWindow.ends_at > at)
        .first()
    )


# ── Rosters ───────────────────────────────────────────────────────────────────

def roster_index(event_id) -> dict[str, tuple]:
    """normalised name → (user_id, team_id) for every player in the event.

    Alt and previous names are included, so a party list that shows someone's
    alt or old name still credits them. Rosters are locked before the event, so this is the whole
    universe of creditable players.
    """
    rows = (
        db.session.query(Users.id, Users.runescape_name, Users.alt_names, Users.previous_names, TeamMember.team_id)
        .join(TeamMember, TeamMember.user_id == Users.id)
        .join(Team, Team.id == TeamMember.team_id)
        .filter(Team.event_id == event_id)
        .all()
    )
    index: dict[str, tuple] = {}
    # Previous names in a second pass, so anyone's current name or alt always
    # wins a clash with someone else's old name.
    for names in (lambda r: [r[1], *(r[2] or [])], lambda r: r[3] or []):
        for row in rows:
            for name in names(row):
                key = rules.normalize_rsn(name)
                if key:
                    index.setdefault(key, (row[0], row[4]))
    return index


def roster_sizes(event_id) -> dict:
    rows = (
        db.session.query(Team.id, db.func.count(TeamMember.id))
        .outerjoin(TeamMember, TeamMember.team_id == Team.id)
        .filter(Team.event_id == event_id)
        .group_by(Team.id)
        .all()
    )
    return {team_id: count for team_id, count in rows}


# ── Reads ─────────────────────────────────────────────────────────────────────

def config(event_id) -> dict:
    """Raids, their modes and drops with points, and the bounty schedule."""
    kc_rules = (RaidKcRule.query.filter_by(event_id=event_id)
                .join(Trigger, Trigger.id == RaidKcRule.trigger_id).all())
    drop_rules = (RaidDropRule.query.filter_by(event_id=event_id)
                  .order_by(RaidDropRule.display_order).all())
    raids = []
    for key, spec in rules.RAIDS.items():
        raids.append({
            'key': key,
            'name': spec['name'],
            'modes': [{'id': str(r.id), 'mode': r.mode, 'trigger': r.trigger.name, 'points': r.points}
                      for r in kc_rules if r.raid == key],
            'drops': [{'id': str(r.id), 'name': r.trigger.name, 'points': r.points,
                       'wiki_id': r.trigger.wiki_id, 'img_path': r.trigger.img_path}
                      for r in drop_rules if r.raid == key],
        })
    return {
        'raids': raids,
        'party_bonus_tiers': [{'min_teammates': m, 'bonus': b} for m, b in rules.PARTY_BONUS_TIERS],
        'bounty': {'points': rules.BOUNTY_POINTS, 'min_teammates': rules.BOUNTY_MIN_TEAMMATES,
                   'window_hours': rules.BOUNTY_WINDOW.total_seconds() / 3600},
        'windows': bounty_schedule(event_id),
    }


def bounty_schedule(event_id) -> list[dict]:
    windows = RaidBountyWindow.query.filter_by(event_id=event_id).order_by(RaidBountyWindow.sequence).all()
    claims = defaultdict(list)
    rows = (
        db.session.query(RaidDrop, Users.runescape_name, Trigger.name)
        .join(Users, Users.id == RaidDrop.user_id)
        .join(RaidDropRule, RaidDropRule.id == RaidDrop.drop_rule_id)
        .join(Trigger, Trigger.id == RaidDropRule.trigger_id)
        .filter(RaidDrop.event_id == event_id, RaidDrop.bounty_window_id.isnot(None))
        .all()
    )
    for drop, rsn, item in rows:
        claims[drop.bounty_window_id].append({
            'team_id': str(drop.team_id), 'player_name': rsn, 'item_name': item,
            'claimed_at': drop.created_at.isoformat(),
        })
    return [{
        'id': str(w.id), 'sequence': w.sequence, 'raid': w.raid,
        'starts_at': w.starts_at.isoformat(), 'ends_at': w.ends_at.isoformat(),
        'claims': claims.get(w.id, []),
    } for w in windows]


def _credit_rows(event_id):
    """(credit, clear, kc points, teammates on that clear for that team)."""
    rows = (
        db.session.query(RaidClearCredit, RaidClear, RaidKcRule.points, RaidKcRule.mode)
        .join(RaidClear, RaidClear.id == RaidClearCredit.clear_id)
        .join(RaidKcRule, RaidKcRule.id == RaidClear.kc_rule_id)
        .filter(RaidClear.event_id == event_id)
        .all()
    )
    teammates = defaultdict(int)
    for credit, clear, _, _ in rows:
        teammates[(clear.id, credit.team_id)] += 1
    return [(credit, clear, pts, mode, teammates[(clear.id, credit.team_id)])
            for credit, clear, pts, mode in rows]


def _drop_rows(event_id):
    return (
        db.session.query(RaidDrop, RaidDropRule.points, RaidDropRule.raid, Trigger.name, Trigger.img_path)
        .join(RaidDropRule, RaidDropRule.id == RaidDrop.drop_rule_id)
        .join(Trigger, Trigger.id == RaidDropRule.trigger_id)
        .filter(RaidDrop.event_id == event_id)
        .all()
    )


def _blank_raid():
    return {'clears': 0, 'kc_points': 0, 'bonus_points': 0, 'drops': 0, 'drop_points': 0,
            'bounty_points': 0, 'tiers': {'1-2': 0, '3-4': 0, '5+': 0}}


def standings(event_id) -> dict:
    """Team standings, raw and roster-scaled, with per-raid breakdowns.

    `clears` counts player-clears (one per credited teammate), which is what
    base points are paid on; `tiers` buckets those by the team's party size.
    `items` maps drop rule id → team id → count for the drop grid.
    """
    teams = Team.query.filter_by(event_id=event_id).order_by(Team.name).all()
    sizes = roster_sizes(event_id)
    populated = [s for s in sizes.values() if s > 0]
    smallest = min(populated) if populated else 0

    per_team = {t.id: {k: _blank_raid() for k in rules.RAID_KEYS} for t in teams}
    items: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))

    for credit, clear, pts, _, n in _credit_rows(event_id):
        bucket = per_team.get(credit.team_id, {}).get(clear.raid)
        if bucket is None:
            continue
        bucket['clears'] += 1
        bucket['kc_points'] += pts
        bucket['bonus_points'] += rules.party_bonus(n)
        bucket['tiers'][rules.party_tier(n)] += 1

    for drop, pts, raid, _, _ in _drop_rows(event_id):
        bucket = per_team.get(drop.team_id, {}).get(raid)
        if bucket is None:
            continue
        bucket['drops'] += 1
        bucket['drop_points'] += pts
        if drop.bounty_window_id:
            bucket['bounty_points'] += rules.BOUNTY_POINTS
        items[str(drop.drop_rule_id)][str(drop.team_id)] += 1

    out = []
    for team in teams:
        raids = per_team[team.id]
        for bucket in raids.values():
            bucket['points'] = (bucket['kc_points'] + bucket['bonus_points']
                                + bucket['drop_points'] + bucket['bounty_points'])
        totals = {key: sum(b[key] for b in raids.values())
                  for key in ('clears', 'kc_points', 'bonus_points', 'drops', 'drop_points',
                              'bounty_points', 'points')}
        tiers = {t: sum(b['tiers'][t] for b in raids.values()) for t in ('1-2', '3-4', '5+')}
        roster = sizes.get(team.id, 0)
        out.append({
            'team_id': str(team.id), 'name': team.name, 'color': team.color, 'image_url': team.image_url,
            'roster_size': roster,
            'scale': round(rules.roster_scale(roster, smallest), 4),
            'raw_points': totals['points'],
            'points': rules.scaled(totals['points'], roster, smallest),
            'totals': totals, 'tiers': tiers, 'raids': raids,
        })

    out.sort(key=lambda t: (-t['points'], t['name'].lower()))
    for rank, row in enumerate(out, start=1):
        row['rank'] = rank
    return {'smallest_roster': smallest, 'standings': out,
            'items': {k: dict(v) for k, v in items.items()}}


def players(event_id) -> list[dict]:
    """Every rostered player, with per-raid clears and points and their drops.

    Player points are unscaled: scaling is a team-level adjustment.
    """
    roster = (
        db.session.query(Users.id, Users.runescape_name, Team.id, Team.name, Team.color)
        .join(TeamMember, TeamMember.user_id == Users.id)
        .join(Team, Team.id == TeamMember.team_id)
        .filter(Team.event_id == event_id)
        .all()
    )
    by_user = {}
    for user_id, rsn, team_id, team_name, color in roster:
        by_user[user_id] = {
            'player_id': str(user_id), 'player_name': rsn,
            'team_id': str(team_id), 'team_name': team_name, 'team_color': color,
            'points': 0, 'clears': 0, 'teammate_sum': 0,
            'raids': {k: {'clears': 0, 'points': 0} for k in rules.RAID_KEYS},
            'drops': [],
        }

    for credit, clear, pts, _, n in _credit_rows(event_id):
        p = by_user.get(credit.user_id)
        if not p:
            continue
        earned = pts + rules.party_bonus(n)
        p['points'] += earned
        p['clears'] += 1
        p['teammate_sum'] += n
        p['raids'][clear.raid]['clears'] += 1
        p['raids'][clear.raid]['points'] += earned

    for drop, pts, raid, name, img in _drop_rows(event_id):
        p = by_user.get(drop.user_id)
        if not p:
            continue
        bounty = rules.BOUNTY_POINTS if drop.bounty_window_id else 0
        p['points'] += pts + bounty
        p['raids'][raid]['points'] += pts + bounty
        p['drops'].append({'item_name': name, 'raid': raid, 'points': pts, 'bounty_points': bounty,
                           'img_path': drop.img_path or img, 'created_at': drop.created_at.isoformat()})

    out = []
    for p in by_user.values():
        p['avg_teammates'] = round(p['teammate_sum'] / p['clears'], 1) if p['clears'] else None
        del p['teammate_sum']
        p['drops'].sort(key=lambda d: d['created_at'])
        out.append(p)
    out.sort(key=lambda p: (-p['points'], p['player_name'].lower()))
    for rank, p in enumerate(out, start=1):
        p['rank'] = rank
    return out


def recent(event_id, page: int = 1, per_page: int = 20, team_id=None) -> dict:
    """Newest-first feed: one entry per team per clear, and one per drop."""
    teams = {t.id: t for t in Team.query.filter_by(event_id=event_id).all()}
    names = dict(db.session.query(Users.id, Users.runescape_name)
                 .join(TeamMember, TeamMember.user_id == Users.id)
                 .join(Team, Team.id == TeamMember.team_id)
                 .filter(Team.event_id == event_id).all())

    clears = {}
    for credit, clear, pts, mode, n in _credit_rows(event_id):
        key = (clear.id, credit.team_id)
        entry = clears.setdefault(key, {
            'kind': 'clear', 'id': f'{clear.id}:{credit.team_id}', 'raid': clear.raid, 'mode': mode,
            'team_id': str(credit.team_id), 'teammates': n, 'players': [],
            'points_each': pts + rules.party_bonus(n), 'bonus_each': rules.party_bonus(n),
            'created_at': clear.completed_at.isoformat(),
        })
        entry['players'].append(names.get(credit.user_id))

    entries = list(clears.values())
    for drop, pts, raid, name, img in _drop_rows(event_id):
        entries.append({
            'kind': 'drop', 'id': str(drop.id), 'raid': raid, 'item_name': name,
            'team_id': str(drop.team_id), 'player_name': names.get(drop.user_id),
            'teammates': drop.teammates_in_party, 'points': pts,
            'bounty_points': rules.BOUNTY_POINTS if drop.bounty_window_id else 0,
            'img_path': drop.img_path or img, 'created_at': drop.created_at.isoformat(),
        })

    if team_id:
        entries = [e for e in entries if e['team_id'] == str(team_id)]
    for e in entries:
        team = teams.get(_uuid(e['team_id']))
        e['team_name'] = team.name if team else None
        e['team_color'] = team.color if team else None
        if e['kind'] == 'clear':
            e['players'] = sorted(p for p in e['players'] if p)

    entries.sort(key=lambda e: e['created_at'], reverse=True)
    total = len(entries)
    pages = (total + per_page - 1) // per_page if per_page else 0
    start = (page - 1) * per_page
    return {'items': entries[start:start + per_page], 'page': page, 'per_page': per_page,
            'total': total, 'pages': pages, 'has_next': page < pages, 'has_prev': page > 1}


def _uuid(value):
    import uuid
    try:
        return uuid.UUID(value)
    except (TypeError, ValueError):
        return None
