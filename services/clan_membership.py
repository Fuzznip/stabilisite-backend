"""Leaving the clan: removing a member, and the staff follow-up when a member
leaves the Discord server.

A member who leaves the server is removed from the clan here straight away, but
someone on staff still has to remove them from the clan in-game. A ClanDeparture
row tracks that follow-up until staff confirm it is done.
"""
import datetime
from typing import List, Optional

from app import db
from helper.clan_points_helper import increment_clan_points, PointTag
from helper.set_discord_role import add_discord_role, remove_discord_role, remove_discord_roles
from models.models import ClanDeparture, Users

TRIALIST_RANK = "Trialist"
# The rank a trialist gets when their trial is approved.
FULL_MEMBER_RANK = "Quester"


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def remove_from_clan(user: Users, update_discord_roles: bool = True) -> None:
    """Makes a member a guest: membership, rank, time points and (unless they
    are no longer in the server) their Discord roles."""
    old_rank = user.rank
    user.is_member = False
    user.rank = "Guest"
    if update_discord_roles:
        add_discord_role(user, "Guest")
        # The rank they held, not the Guest rank just set (which would undo the line above).
        remove_discord_roles(user, ["Member"] + ([old_rank] if old_rank and old_rank != "Guest" else []))
    increment_clan_points(
        user_id=user.discord_id,
        points=-(user.time_points or 0),
        tag=PointTag.TIME,
        message="Removed from clan",
    )
    user.time_points = 0
    user.timestamp = _now()
    db.session.commit()


def promote_trialist(user: Users) -> None:
    """Makes a trialist a full member. The caller commits; the user must be a Trialist."""
    user.rank = FULL_MEMBER_RANK
    add_discord_role(user, FULL_MEMBER_RANK)
    remove_discord_role(user, TRIALIST_RANK)


def record_departure(discord_id: str) -> Optional[ClanDeparture]:
    """Called when `discord_id` has left the Discord server. A clan member is
    removed from the clan and gets a departure for staff to action; anyone else
    (a guest, someone with no site account) needs nothing and returns None."""
    user = Users.query.filter_by(discord_id=str(discord_id)).first()
    if user is None or not user.is_member:
        return None

    departure = ClanDeparture(
        discord_id=user.discord_id,
        runescape_name=user.runescape_name,
        alt_names=[name for name in (user.alt_names or []) if name],
        previous_rank=user.rank,
        left_at=_now(),
    )
    db.session.add(departure)
    # Their roles went with them when they left, so there is nothing to change in Discord.
    remove_from_clan(user, update_discord_roles=False)
    return departure


def pending_departures() -> List[ClanDeparture]:
    return (ClanDeparture.query.filter(ClanDeparture.actioned_at.is_(None))
            .order_by(ClanDeparture.left_at).all())


def mark_actioned(departure: ClanDeparture, actioned_by: str) -> ClanDeparture:
    """Records that staff removed the player in-game. The first confirmation wins."""
    if departure.actioned_at is None:
        departure.actioned_by = str(actioned_by)
        departure.actioned_at = _now()
        db.session.commit()
    return departure


def serialize_departure(departure: ClanDeparture) -> dict:
    return {
        "id": str(departure.id),
        "discord_id": departure.discord_id,
        "runescape_name": departure.runescape_name,
        "alt_names": departure.alt_names or [],
        "previous_rank": departure.previous_rank,
        "left_at": departure.left_at.isoformat(),
        "discord_message_id": departure.discord_message_id,
        "status": "pending" if departure.actioned_at is None else "actioned",
        "actioned_by": departure.actioned_by,
        "actioned_at": departure.actioned_at.isoformat() if departure.actioned_at else None,
    }
