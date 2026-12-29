"""Reads the clan's member list from the Wise Old Man API.

Wise Old Man only knows what the clan last synced to it from the in-game
RuneLite plugin, so the list is as fresh as the last sync, not live.
"""
import os
import time
from typing import List, Optional, TypedDict

import requests

WOM_API = "https://api.wiseoldman.net/v2"
USER_AGENT = "stability-clan-roster"


class WomError(Exception):
    """Wise Old Man could not be read."""


class WomMember(TypedDict):
    player_id: int
    rsn: str
    role: str


def fetch_group_members() -> Optional[List[WomMember]]:
    """Every member of the group WOM_GROUP_ID. None when no group is configured."""
    group_id = os.getenv("WOM_GROUP_ID")
    if not group_id:
        return None

    try:
        response = requests.get(f"{WOM_API}/groups/{group_id}", headers=_headers(USER_AGENT), timeout=30)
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



def _headers(user_agent):
    headers = {"User-Agent": user_agent}
    api_key = os.getenv("WOM_API_KEY")
    if api_key:
        headers["x-api-key"] = api_key
    return headers


def fetch_group_bulk_hiscores():
    """Read the group's current snapshots without asking WOM to update players."""
    group_id = os.getenv("WOM_GROUP_ID")
    if not group_id or not group_id.isdecimal():
        raise WomError("WOM_GROUP_ID must be set to the clan's numeric WOM group ID")
    url = f"{WOM_API}/groups/{group_id}/bulk-hiscores"
    headers = _headers("stability-clan-activity")
    try:
        response = requests.get(url, headers=headers, timeout=45)
        if response.status_code == 429:
            delay = response.headers.get("Retry-After", "15")
            time.sleep(min(60, max(1, int(delay))) if delay.isdecimal() else 15)
            response = requests.get(url, headers=headers, timeout=45)
        response.raise_for_status()
        return response.json()
    except (requests.exceptions.RequestException, ValueError) as error:
        raise WomError(f"Wise Old Man bulk hiscores could not be read ({type(error).__name__})") from error
