"""What a trial verdict does to the clan's own records.

The trial board keeps to its own tables; this is its one bridge to users and
applications. Each change is idempotent, so the board can safely call it again
after a failure. Needs the Flask app context.
"""
from app import db
from services.clan_membership import FULL_MEMBER_RANK, TRIALIST_RANK, promote_trialist, remove_from_clan
from models.models import ClanApplications, Users


class ClanMembers:
    @staticmethod
    def _member(discord_id):
        user = Users.query.filter_by(discord_id=str(discord_id)).first()
        return user if user is not None and user.is_member else None

    def remove(self, discord_id):
        """A failed trial: out of the clan. False if they had already left."""
        user = self._member(discord_id)
        if user is None:
            return False
        remove_from_clan(user)
        db.session.commit()
        return True

    def promote(self, discord_id):
        """An approved trial: Trialist to Quester. True if they are a Quester afterwards
        (so asking twice is harmless); False if they left or hold some other rank."""
        user = self._member(discord_id)
        if user is None or user.rank not in (TRIALIST_RANK, FULL_MEMBER_RANK):
            return False
        if user.rank == TRIALIST_RANK:
            promote_trialist(user)
            db.session.commit()
        return True

    def channel_closed(self, channel_id):
        """The trial channel was deleted, so applications must stop pointing at it:
        applying again reuses the application row and would otherwise get no channel."""
        ClanApplications.query.filter_by(discord_channel_id=str(channel_id)).update(
            {"discord_channel_id": None}, synchronize_session=False)
        db.session.commit()
