"""Reads the clan's member list from the Wise Old Man API.

Wise Old Man only knows what the clan last synced to it from the in-game
RuneLite plugin, so the list is as fresh as the last sync, not live.
"""
import os
from typing import List, Optional, TypedDict

import requests

WOM_API = "https://api.wiseoldman.net/v2"
USER_AGENT = "stability-clan-roster"


class WomError(Exception):
    """Wise Old Man couldn't be read; the roster must be left as it is."""


class WomMember(TypedDict):
    player_id: int
    rsn: str
    role: str


def fetch_group_members() -> Optional[List[WomMember]]:
    """Every member of the group WOM_GROUP_ID. None when no group is configured."""
    group_id = os.getenv("WOM_GROUP_ID")
    if not group_id:
        return None

    headers = {"User-Agent": USER_AGENT}
    if os.getenv("WOM_API_KEY"):
        headers["x-api-key"] = os.getenv("WOM_API_KEY")
    try:
        response = requests.get(f"{WOM_API}/groups/{group_id}", headers=headers, timeout=30)
        response.raise_for_status()
        return [
            {
                "player_id": membership["player"]["id"],
                "rsn": membership["player"]["displayName"],
                "role": membership["role"],
            }
            for membership in response.json()["memberships"]
        ]
    except (requests.exceptions.RequestException, ValueError, KeyError, TypeError) as error:
        raise WomError(f"Wise Old Man group {group_id} could not be read ({type(error).__name__})") from error
