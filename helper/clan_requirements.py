"""Minimum account requirements for joining the clan, checked against the OSRS hiscores."""
import logging
import os
import time
from dataclasses import dataclass
from typing import Dict, List, Optional

import requests

HISCORES_URL = "https://secure.runescape.com/m=hiscore_oldschool/index_lite.json"
HISCORES_ATTEMPTS = 3

# Defaults; override with the env vars named in clan_requirements().
DEFAULT_MIN_TOTAL_LEVEL = 1750
DEFAULT_MIN_COMBAT_LEVEL = 110

# Requirement names, as shown to staff and used as keys.
TOTAL_LEVEL = "Total level"
COMBAT_LEVEL = "Combat level"


@dataclass
class RequirementResult:
    name: str
    required: int
    actual: int

    @property
    def met(self) -> bool:
        return self.actual >= self.required


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        logging.warning(f"{name} is not a number, using default {default}")
        return default


def clan_requirements() -> Dict[str, int]:
    """Current minimums. Read on every call so an env change needs no code change."""
    return {
        TOTAL_LEVEL: _env_int("CLAN_MIN_TOTAL_LEVEL", DEFAULT_MIN_TOTAL_LEVEL),
        COMBAT_LEVEL: _env_int("CLAN_MIN_COMBAT_LEVEL", DEFAULT_MIN_COMBAT_LEVEL),
    }


def fetch_skill_levels(runescape_name: str) -> Optional[Dict[str, int]]:
    """Skill name -> level from the hiscores, or None if the player can't be looked up
    (not on the hiscores, or the hiscores are down)."""
    # The hiscores intermittently answer 502, so retry anything but "player not found".
    for attempt in range(HISCORES_ATTEMPTS):
        try:
            response = requests.get(HISCORES_URL, params={"player": runescape_name}, timeout=5)
            if response.status_code == 404:
                logging.warning(f"'{runescape_name}' is not on the hiscores")
                return None
            response.raise_for_status()
            skills = response.json()["skills"]
            # Unranked skills come back as level 1 (or -1); never count them below 1.
            return {skill["name"]: max(int(skill["level"]), 1) for skill in skills}
        except (requests.exceptions.RequestException, ValueError, KeyError, TypeError) as e:
            logging.warning(f"Hiscores lookup failed for '{runescape_name}' (attempt {attempt + 1}): {e}")
            time.sleep(0.5)
    return None


def combat_level(levels: Dict[str, int]) -> int:
    def lvl(skill: str) -> int:
        return levels.get(skill, 1)

    base = 0.25 * (lvl("Defence") + lvl("Hitpoints") + lvl("Prayer") // 2)
    melee = 0.325 * (lvl("Attack") + lvl("Strength"))
    ranged = 0.325 * (lvl("Ranged") * 3 // 2)
    magic = 0.325 * (lvl("Magic") * 3 // 2)
    # Round away float noise (e.g. 125.99999) before flooring.
    return int(round(base + max(melee, ranged, magic), 6))


def total_level(levels: Dict[str, int]) -> int:
    individual = sum(level for name, level in levels.items() if name != "Overall")
    # "Overall" is unranked (1 after clamping) for low totals; the sum is always right.
    return max(levels.get("Overall", 0), individual)


def evaluate_requirements(levels: Dict[str, int]) -> List[RequirementResult]:
    actual = {TOTAL_LEVEL: total_level(levels), COMBAT_LEVEL: combat_level(levels)}
    return [RequirementResult(name, required, actual[name]) for name, required in clan_requirements().items()]


def check_clan_requirements(runescape_name: str) -> Optional[List[RequirementResult]]:
    """Per-requirement results for the player, or None if the hiscores lookup failed."""
    levels = fetch_skill_levels(runescape_name)
    if levels is None:
        return None
    return evaluate_requirements(levels)
