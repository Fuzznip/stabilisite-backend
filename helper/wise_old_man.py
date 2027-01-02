"""Reads the clan's member list and competitions from the Wise Old Man API.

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


def _headers(user_agent=USER_AGENT) -> dict:
    headers = {"User-Agent": user_agent}
    if os.getenv("WOM_API_KEY"):
        headers["x-api-key"] = os.getenv("WOM_API_KEY")
    return headers


def fetch_group_members() -> Optional[List[WomMember]]:
    """Every member of the group WOM_GROUP_ID. None when no group is configured."""
    group_id = os.getenv("WOM_GROUP_ID")
    if not group_id:
        return None

    try:
        response = requests.get(f"{WOM_API}/groups/{group_id}", headers=_headers(), timeout=30)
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


def fetch_group_bulk_hiscores():
    """Read the group's current snapshots without asking WOM to update players."""
    return fetch_activity_group("/bulk-hiscores")


def fetch_activity_group(path="", params=None):
    """Read group metadata or bulk activity with bounded rate-limit retry."""
    group_id = os.getenv("WOM_GROUP_ID")
    if not group_id or not group_id.isdecimal():
        raise WomError("WOM_GROUP_ID must be set to the clan's numeric WOM group ID")
    url = f"{WOM_API}/groups/{group_id}{path}"
    headers = {**_headers("stability-clan-activity"), "Accept-Encoding": "identity"}
    try:
        try:
            response = requests.get(url, params=params, headers=headers, timeout=45)
        except (requests.Timeout, requests.ConnectionError, requests.exceptions.ChunkedEncodingError):
            # A single truncated bulk response would otherwise discard all comparisons.
            time.sleep(5)
            response = requests.get(url, params=params, headers=headers, timeout=45)
        if response.status_code == 429:
            delay = response.headers.get("Retry-After", "15")
            time.sleep(min(60, max(1, int(delay))) if delay.isdecimal() else 15)
            response = requests.get(url, params=params, headers=headers, timeout=45)
        response.raise_for_status()
        return response.json()
    except (requests.exceptions.RequestException, ValueError) as error:
        raise WomError(f"Wise Old Man group activity could not be read ({type(error).__name__})") from error


class WomGain(TypedDict):
    player_id: int
    rsn: str
    gained: int


def fetch_competition_gains(competition_id: str, metric: str) -> List[WomGain]:
    """XP each participant has gained in one skill since the competition started."""
    try:
        response = requests.get(
            f"{WOM_API}/competitions/{competition_id}", params={"metric": metric}, headers=_headers(), timeout=30,
        )
        response.raise_for_status()
        return [
            {
                "player_id": participation["player"]["id"],
                "rsn": participation["player"]["displayName"],
                "gained": participation["progress"]["gained"],
            }
            for participation in response.json()["participations"]
        ]
    except (requests.exceptions.RequestException, ValueError, KeyError, TypeError) as error:
        raise WomError(f"Wise Old Man competition {competition_id} could not be read ({type(error).__name__})") from error


def request_competition_update(competition_id: str, verification_code: str) -> None:
    """Ask Wise Old Man to refresh every participant. It does so in its own time."""
    try:
        response = requests.post(
            f"{WOM_API}/competitions/{competition_id}/update-all",
            json={"verificationCode": verification_code}, headers=_headers(), timeout=30,
        )
        response.raise_for_status()
    except requests.exceptions.RequestException as error:
        raise WomError(f"Wise Old Man competition {competition_id} could not be refreshed ({type(error).__name__})") from error
