"""The in-game clan roster, mirrored from the clan's Wise Old Man group.

One row per account that is or was in the clan, keyed on the Wise Old Man
player id, which survives name changes. services/clan_roster.py keeps it in
step with Wise Old Man and records what changed.
"""
import datetime
import uuid

from sqlalchemy.dialects.postgresql import UUID

from app import db
from helper.helpers import Serializer

# Accounts holding this in-game rank are alts of another member.
ALT_ROLE = 'miner'

EVENT_JOINED = 'joined'
EVENT_LEFT = 'left'
EVENT_NAME_CHANGED = 'name_changed'
EVENT_BECAME_ALT = 'became_alt'
EVENT_NO_LONGER_ALT = 'no_longer_alt'


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


class ClanAccount(db.Model, Serializer):
    __tablename__ = 'clan_accounts'

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    wom_player_id = db.Column(db.Integer, nullable=False, unique=True)
    rsn = db.Column(db.String, nullable=False)  # display name, as Wise Old Man shows it
    role = db.Column(db.String, nullable=False)  # in-game rank, e.g. "miner", "iron"
    # The site user this account belongs to. Mains are matched by name; alts are linked by staff.
    user_id = db.Column(UUID(as_uuid=True), db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True, index=True)
    in_clan = db.Column(db.Boolean, nullable=False, default=True)
    first_seen_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_now)
    left_at = db.Column(db.DateTime(timezone=True), nullable=True)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_now, onupdate=_now)

    @property
    def is_alt(self):
        return self.role == ALT_ROLE


class ClanRosterEvent(db.Model, Serializer):
    """Something that changed on the roster. Kept as history; `notified_at` is
    empty until staff have been told about it in Discord."""
    __tablename__ = 'clan_roster_events'

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id = db.Column(UUID(as_uuid=True), db.ForeignKey('clan_accounts.id', ondelete='CASCADE'), nullable=False)
    type = db.Column(db.String, nullable=False)  # one of the EVENT_* values
    rsn = db.Column(db.String, nullable=False)  # the account's name after the event
    old_rsn = db.Column(db.String, nullable=True)  # name changes only
    is_alt = db.Column(db.Boolean, nullable=False, default=False)
    # The account's owner when it happened.
    user_id = db.Column(UUID(as_uuid=True), db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    note = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_now, index=True)
    notified_at = db.Column(db.DateTime(timezone=True), nullable=True)
