"""Clan membership changes that more than one part of the backend makes."""
from datetime import datetime, timezone

from helper.clan_points_helper import increment_clan_points, PointTag
from helper.set_discord_role import add_discord_role, remove_discord_role, remove_discord_roles

TRIALIST_RANK = "Trialist"
# The rank a trialist gets when their trial is approved.
FULL_MEMBER_RANK = "Quester"


def remove_from_clan(user):
    """Makes a member a guest: membership, rank, time points and Discord roles.

    The caller commits. The user must currently be a member.
    """
    old_rank = user.rank
    user.is_member = False
    user.rank = "Guest"
    add_discord_role(user, "Guest")
    # The rank they held, not the Guest rank just set (which would undo the line above).
    remove_discord_roles(user, ["Member"] + ([old_rank] if old_rank and old_rank != "Guest" else []))
    increment_clan_points(
        user_id=user.discord_id,
        points=-(user.time_points or 0),
        tag=PointTag.TIME,
        message="Removed from clan"
    )
    user.time_points = 0
    user.timestamp = datetime.now(timezone.utc)


def promote_trialist(user):
    """Makes a trialist a full member. The caller commits; the user must be a Trialist."""
    user.rank = FULL_MEMBER_RANK
    add_discord_role(user, FULL_MEMBER_RANK)
    remove_discord_role(user, TRIALIST_RANK)
