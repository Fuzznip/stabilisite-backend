"""Raid Forever: the scoring rules, with no database in sight.

Everything here is a pure function or a constant, so the rules can be read in
one place and tested without Postgres. The handler and the read service apply
them; nothing else should restate a point value or a tier.

Point values seeded into a new event come from RAIDS. After setup they live in
raid_kc_rules / raid_drop_rules and can be edited per event, because standings
are summed at read time from those rows.
"""
import random
import re
from datetime import datetime, timedelta

# Every KC trigger is the boss name Dink reports in its KILL_COUNT notification,
# which is the game's "Your completed <X> count is" text. Normal ToA, entry
# modes and practice runs are deliberately absent: they score nothing.
RAIDS: dict[str, dict] = {
    'cox': {
        'name': 'Chambers of Xeric',
        'kc': [
            {'trigger': 'Chambers of Xeric', 'mode': 'Regular', 'points': 10},
            {'trigger': 'Chambers of Xeric Challenge Mode', 'mode': 'Challenge Mode', 'points': 17},
        ],
        'drops': {
            200: [
                'Dexterous prayer scroll', 'Arcane prayer scroll', 'Twisted buckler',
                'Dragon hunter crossbow', "Dinh's bulwark", 'Ancestral hat',
                'Ancestral robe top', 'Ancestral robe bottom', 'Dragon claws',
                'Elder maul', 'Kodai insignia',
            ],
            600: ['Twisted bow', 'Olmlet'],
        },
    },
    'tob': {
        'name': 'Theatre of Blood',
        'kc': [
            {'trigger': 'Theatre of Blood', 'mode': 'Normal', 'points': 9},
            {'trigger': 'Theatre of Blood: Hard Mode', 'mode': 'Hard Mode', 'points': 13},
        ],
        'drops': {
            200: [
                'Avernic defender hilt', 'Ghrazi rapier', 'Sanguinesti staff (uncharged)',
                'Justiciar faceguard', 'Justiciar chestguard', 'Justiciar legguards',
            ],
            600: ['Scythe of vitur (uncharged)', "Lil' zik"],
        },
    },
    'toa': {
        'name': 'Tombs of Amascut',
        'kc': [
            {'trigger': 'Tombs of Amascut: Expert Mode', 'mode': 'Expert', 'points': 13},
        ],
        'drops': {
            200: [
                "Osmumten's fang", 'Lightbearer', "Elidinis' ward",
                'Masori mask', 'Masori body', 'Masori chaps',
            ],
            600: ["Tumeken's shadow (uncharged)", "Tumeken's guardian"],
        },
    },
    'tfa': {
        'name': 'The Fractured Archive',
        'kc': [
            {'trigger': 'Fractured Archive', 'mode': 'Normal', 'points': 11},
        ],
        # Horn of Bran and Zorya's tome (uncharged) confirmed from live Dink logs;
        # the rest are the wiki's reward names and still need a real payload.
        'drops': {
            200: ["Archivist's folio", 'Horn of Bran', "Zorya's tome (uncharged)", 'Rondache', 'Ascension crossbows'],
            600: ['Obligator (uncharged)', 'Orion'],
        },
    },
}

RAID_KEYS = tuple(RAIDS)

# Party bonus per credited player, by how many of THAT team's players were in
# the party. A mixed party is scored once per team, each at its own tier.
PARTY_BONUS_TIERS = ((5, 4), (3, 3), (1, 0))  # (minimum teammates, bonus), highest first

BOUNTY_POINTS = 100
BOUNTY_MIN_TEAMMATES = 3
BOUNTY_WINDOW = timedelta(hours=6)

# Everyone in a party gets their own KILL_COUNT notification within seconds of
# each other; no raid can be cleared twice by overlapping parties this fast.
CLEAR_DEDUPE_WINDOW = timedelta(minutes=10)
# Dink fires every party member's KC the moment the raid ends. When several
# teammates report with no party list, KCs this close together are one raid.
PARTYLESS_GROUP_WINDOW = timedelta(seconds=15)

# A pet can arrive both as a LOOT item and through Dink's PET notifier.
DROP_DEDUPE_WINDOW = timedelta(minutes=2)


def party_bonus(teammates: int) -> int:
    for minimum, bonus in PARTY_BONUS_TIERS:
        if teammates >= minimum:
            return bonus
    return 0


def party_tier(teammates: int) -> str:
    """The label the page groups clears by: '1-2', '3-4' or '5+'."""
    if teammates >= 5:
        return '5+'
    if teammates >= 3:
        return '3-4'
    return '1-2'


_SPACES = re.compile(r'\s+')


def normalize_rsn(name: str | None) -> str:
    """Display names compare equal across Dink, WoM and the game.

    RuneLite reports spaces in names as non-breaking spaces, and the game treats
    '_', '-' and ' ' as the same character, so all of them fold to one space.
    """
    if not name:
        return ''
    name = name.replace(' ', ' ').replace('_', ' ').replace('-', ' ')
    return _SPACES.sub(' ', name).strip().lower()


def party_names(party: list[str] | None, submitter: str | None) -> list[str]:
    """The normalised party, always including whoever submitted it."""
    names = {normalize_rsn(n) for n in (party or [])}
    if submitter:
        names.add(normalize_rsn(submitter))
    names.discard('')
    return sorted(names)


def bounty_schedule(raid_keys, count: int, rng: random.Random | None = None) -> list[str]:
    """Which raid each bounty window features.

    Raids rotate evenly: the schedule is shuffled rounds of every raid, so after
    any whole number of rounds each raid has been featured equally often, and a
    partial last round never repeats one. The order changes round to round, and
    a round never opens on the raid the previous one closed with.
    """
    keys = list(raid_keys)
    if count <= 0 or not keys:
        return []
    rng = rng or random.Random()
    out: list[str] = []
    while len(out) < count:
        block = keys[:]
        rng.shuffle(block)
        if out and len(block) > 1 and block[0] == out[-1]:
            # Swap the repeat away from the seam; any other slot is fine.
            swap = rng.randrange(1, len(block))
            block[0], block[swap] = block[swap], block[0]
        out.extend(block)
    return out[:count]


def bounty_windows(start: datetime, end: datetime, raid_keys, rng=None) -> list[tuple[datetime, datetime, str]]:
    """(starts_at, ends_at, raid) for every window from event start to end."""
    if end <= start:
        return []
    count = int(-(-(end - start) // BOUNTY_WINDOW))  # ceil
    raids = bounty_schedule(raid_keys, count, rng)
    windows = []
    for i, raid in enumerate(raids):
        starts = start + BOUNTY_WINDOW * i
        windows.append((starts, min(starts + BOUNTY_WINDOW, end), raid))
    return windows


def roster_scale(roster: int, smallest: int) -> float:
    """Multiplier that puts a bigger team on the smallest team's footing."""
    if roster <= 0 or smallest <= 0:
        return 1.0
    return smallest / roster


def scaled(points: int, roster: int, smallest: int) -> int:
    return int(round(points * roster_scale(roster, smallest)))
