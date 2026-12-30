from app import db
from sqlalchemy.dialects.postgresql import UUID, ARRAY, JSONB
from helper.helpers import Serializer
import uuid
import datetime

# =========================================
# NEW EVENT SYSTEM MODELS
# Schema: new_stability
# =========================================

class Event(db.Model, Serializer):
    __tablename__ = 'events'
    __table_args__ = {'schema': 'new_stability'}

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = db.Column(db.String(255), nullable=False)
    start_date = db.Column(db.DateTime(timezone=True), nullable=False)
    end_date = db.Column(db.DateTime(timezone=True), nullable=False)
    release_date = db.Column(db.DateTime(timezone=True), nullable=True)  # When the event becomes publicly visible
    thread_id = db.Column(db.String(255))  # Discord thread ID for notifications
    test_started_at = db.Column(db.DateTime(timezone=True))  # Set while the event is being tested, see services/event_test.py
    test_thread_id = db.Column(db.String(255))  # Where a test posts instead of thread_id
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))

    type = db.Column(db.String(50), nullable=True)  # 'conquest', 'bingo', etc.

    # Relationships
    teams = db.relationship('Team', back_populates='event', cascade='all, delete-orphan')
    tiles = db.relationship('Tile', back_populates='event', cascade='all, delete-orphan')
    regions = db.relationship('Region', back_populates='event', cascade='all, delete-orphan')

    def serialize(self):
        return Serializer.serialize(self)

    def is_active(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        return self.start_date <= now <= self.end_date


class Team(db.Model, Serializer):
    __tablename__ = 'teams'
    __table_args__ = (
        db.UniqueConstraint('event_id', 'name', name='teams_unique_name_per_event'),
        {'schema': 'new_stability'}
    )

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.events.id', ondelete='CASCADE'), nullable=False)
    name = db.Column(db.String(255), nullable=False)
    image_url = db.Column(db.String(512))
    color = db.Column(db.String(7), nullable=True)
    points = db.Column(db.Integer, nullable=False, default=0)
    is_test = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())  # Removed when the event's test ends
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))

    # Relationships
    event = db.relationship('Event', back_populates='teams')
    members = db.relationship('TeamMember', back_populates='team', cascade='all, delete-orphan')
    tile_statuses = db.relationship('TileStatus', back_populates='team', cascade='all, delete-orphan')
    task_statuses = db.relationship('TaskStatus', back_populates='team', cascade='all, delete-orphan')
    challenge_statuses = db.relationship('ChallengeStatus', back_populates='team', cascade='all, delete-orphan')

    def serialize(self):
        return Serializer.serialize(self)


class TeamMember(db.Model, Serializer):
    __tablename__ = 'team_members'
    __table_args__ = (
        db.UniqueConstraint('team_id', 'user_id', name='team_members_unique_user_per_team'),
        {'schema': 'new_stability'}
    )

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    team_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.teams.id', ondelete='CASCADE'), nullable=False)
    user_id = db.Column(UUID(as_uuid=True), db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))

    # Relationships
    team = db.relationship('Team', back_populates='members')
    # user relationship points to public.users table (existing Users model)

    def serialize(self):
        return Serializer.serialize(self)


class Action(db.Model, Serializer):
    __tablename__ = 'actions'
    __table_args__ = (
        db.UniqueConstraint('request_id', name='actions_unique_request_id'),
        {'schema': 'new_stability'}
    )

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    player_id = db.Column(UUID(as_uuid=True), db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    type = db.Column(db.String(50), nullable=False, default='DROP')  # KC, DROP, QUEST, ACHIEVEMENT, DIARY, SKILL, etc.
    name = db.Column(db.String(255), nullable=False)
    source = db.Column(db.String(255))
    quantity = db.Column(db.Integer, nullable=False, default=1)
    value = db.Column(db.Integer)  # Item value or other numeric value associated with the action
    date = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))
    request_id = db.Column(db.String(255), nullable=True, unique=True)
    party = db.Column(ARRAY(db.String), nullable=True)  # RSNs from Dink's extra.party (raids only); NULL when not sent

    # Relationships
    challenge_proofs = db.relationship('ChallengeProof', back_populates='action', cascade='all, delete-orphan')

    def serialize(self):
        return Serializer.serialize(self)


class Trigger(db.Model, Serializer):
    __tablename__ = 'triggers'
    __table_args__ = (
        db.UniqueConstraint('name', 'source', name='triggers_unique_name_source'),
        {'schema': 'new_stability'}
    )

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = db.Column(db.String(255), nullable=False)
    source = db.Column(db.String(255))
    type = db.Column(db.String(50), nullable=False, default='DROP')
    img_path = db.Column(db.String(512))
    wiki_id = db.Column(db.Integer)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))

    # Relationships
    challenges = db.relationship('Challenge', back_populates='trigger')

    def serialize(self):
        return Serializer.serialize(self)


class Tile(db.Model, Serializer):
    __tablename__ = 'tiles'
    __table_args__ = (
        db.UniqueConstraint('event_id', 'index', name='tiles_unique_index_per_event'),
        {'schema': 'new_stability'}
    )

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.events.id', ondelete='CASCADE'), nullable=False)
    name = db.Column(db.String(255), nullable=False)
    img_src = db.Column(db.String(512))
    index = db.Column(db.Integer, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))

    # Relationships
    event = db.relationship('Event', back_populates='tiles')
    tasks = db.relationship('Task', back_populates='tile', cascade='all, delete-orphan')
    tile_statuses = db.relationship('TileStatus', back_populates='tile', cascade='all, delete-orphan')

    def serialize(self):
        return Serializer.serialize(self)


class Task(db.Model, Serializer):
    __tablename__ = 'tasks'
    __table_args__ = {'schema': 'new_stability'}

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tile_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.tiles.id', ondelete='CASCADE'), nullable=False)
    name = db.Column(db.String(255), nullable=False)
    require_all = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))

    # Relationships
    tile = db.relationship('Tile', back_populates='tasks')
    challenges = db.relationship('Challenge', back_populates='task', cascade='all, delete-orphan')
    task_statuses = db.relationship('TaskStatus', back_populates='task', cascade='all, delete-orphan')

    def serialize(self):
        return Serializer.serialize(self)


class Challenge(db.Model, Serializer):
    __tablename__ = 'challenges'
    __table_args__ = {'schema': 'new_stability'}

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    task_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.tasks.id', ondelete='CASCADE'), nullable=True)
    parent_challenge_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.challenges.id', ondelete='CASCADE'))
    trigger_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.triggers.id', ondelete='RESTRICT'), nullable=True)
    require_all = db.Column(db.Boolean, nullable=False, default=False)
    quantity = db.Column(db.Integer, nullable=True, default=1)
    value = db.Column(db.Integer, nullable=False, default=1)
    count_per_action = db.Column(db.Integer, nullable=True, default=None)  # If set, each action counts as this value regardless of action quantity
    min_quantity_per_action = db.Column(db.Integer, nullable=True, default=None)  # If set, action is ignored unless submission.quantity >= this value
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))

    # Relationships
    task = db.relationship('Task', back_populates='challenges')
    trigger = db.relationship('Trigger', back_populates='challenges')
    parent = db.relationship('Challenge', remote_side=[id], backref='children')
    challenge_statuses = db.relationship('ChallengeStatus', back_populates='challenge', cascade='all, delete-orphan')

    def serialize(self):
        return Serializer.serialize(self)


class TileStatus(db.Model, Serializer):
    __tablename__ = 'tile_statuses'
    __table_args__ = (
        db.UniqueConstraint('team_id', 'tile_id', name='tile_statuses_unique_team_tile'),
        {'schema': 'new_stability'}
    )

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    team_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.teams.id', ondelete='CASCADE'), nullable=False)
    tile_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.tiles.id', ondelete='CASCADE'), nullable=False)
    tasks_completed = db.Column(db.Integer, nullable=False, default=0)  # 0=none, 1=bronze, 2=silver, 3=gold
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))

    # Relationships
    team = db.relationship('Team', back_populates='tile_statuses')
    tile = db.relationship('Tile', back_populates='tile_statuses')

    def serialize(self):
        return Serializer.serialize(self)

    def get_medal_level(self):
        """Returns medal level: 'none', 'bronze', 'silver', 'gold'"""
        medal_map = {0: 'none', 1: 'bronze', 2: 'silver', 3: 'gold'}
        return medal_map.get(self.tasks_completed, 'none')


class TaskStatus(db.Model, Serializer):
    __tablename__ = 'task_statuses'
    __table_args__ = (
        db.UniqueConstraint('team_id', 'task_id', name='task_statuses_unique_team_task'),
        {'schema': 'new_stability'}
    )

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    team_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.teams.id', ondelete='CASCADE'), nullable=False)
    task_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.tasks.id', ondelete='CASCADE'), nullable=False)
    completed = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))

    # Relationships
    team = db.relationship('Team', back_populates='task_statuses')
    task = db.relationship('Task', back_populates='task_statuses')

    def serialize(self):
        return Serializer.serialize(self)


class ChallengeStatus(db.Model, Serializer):
    """Progress on a challenge, owned by exactly one of a team or a player.

    Team-owned rows are what bingo and conquest write. Player-owned rows
    (team_id NULL) are what boss of the week writes, since that event scores
    individuals. A CHECK constraint enforces exactly-one-owner, and the
    uniqueness of (owner, challenge) is two partial indexes rather than one
    constraint — see migration 015.
    """
    __tablename__ = 'challenge_statuses'
    __table_args__ = {'schema': 'new_stability'}

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    team_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.teams.id', ondelete='CASCADE'), nullable=True)
    player_id = db.Column(UUID(as_uuid=True), db.ForeignKey('users.id', ondelete='CASCADE'), nullable=True)
    challenge_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.challenges.id', ondelete='CASCADE'), nullable=False)
    quantity = db.Column(db.Integer, nullable=False, default=0)
    completed = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))

    # Relationships
    team = db.relationship('Team', back_populates='challenge_statuses')
    challenge = db.relationship('Challenge', back_populates='challenge_statuses')
    proofs = db.relationship('ChallengeProof', back_populates='challenge_status', cascade='all, delete-orphan')

    def serialize(self):
        return Serializer.serialize(self)


class ChallengeProof(db.Model, Serializer):
    __tablename__ = 'challenge_proofs'
    __table_args__ = (
        db.UniqueConstraint('challenge_status_id', 'action_id', name='challenge_proofs_unique_status_action'),
        {'schema': 'new_stability'}
    )

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    challenge_status_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.challenge_statuses.id', ondelete='CASCADE'), nullable=False)
    action_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.actions.id', ondelete='CASCADE'), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))
    img_path = db.Column(db.String(512))

    # Relationships
    challenge_status = db.relationship('ChallengeStatus', back_populates='proofs')
    action = db.relationship('Action', back_populates='challenge_proofs')

    def serialize(self):
        return Serializer.serialize(self)


class DailyRiddle(db.Model, Serializer):
    __tablename__ = 'daily_riddles'
    __table_args__ = {'schema': 'new_stability'}

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.events.id', ondelete='CASCADE'), nullable=False)
    name = db.Column(db.String(255), nullable=False)
    riddle = db.Column(db.Text, nullable=False)
    item_name = db.Column(db.String(255), nullable=False)
    location = db.Column(db.String(255), nullable=False)
    image_link = db.Column(db.String(512))
    release_timestamp = db.Column(db.DateTime(timezone=True), nullable=False)
    last_edited_timestamp = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))

    def serialize(self):
        return Serializer.serialize(self)


class DailyRiddleSolution(db.Model, Serializer):
    __tablename__ = 'daily_riddle_solutions'
    __table_args__ = (
        db.UniqueConstraint('team_id', 'riddle_id', name='riddle_solutions_unique_team_riddle'),
        {'schema': 'new_stability'}
    )

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    team_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.teams.id', ondelete='CASCADE'), nullable=False)
    riddle_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.daily_riddles.id', ondelete='CASCADE'), nullable=False)
    solved_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))

    def serialize(self):
        return Serializer.serialize(self)


# =========================================
# CONQUEST EVENT MODELS
# =========================================

class Region(db.Model, Serializer):
    __tablename__ = 'regions'
    __table_args__ = {'schema': 'new_stability'}

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.events.id', ondelete='CASCADE'), nullable=False)
    name = db.Column(db.String(255), nullable=False)
    controlling_team_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.teams.id', ondelete='SET NULL'), nullable=True)
    green_logged_teams = db.Column(ARRAY(UUID(as_uuid=True)), nullable=False, server_default='{}')
    image_url = db.Column(db.String(512), nullable=True)
    offset_x = db.Column(db.Integer, nullable=True)
    offset_y = db.Column(db.Integer, nullable=True)
    points = db.Column(db.Integer, nullable=False, server_default='20')
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))

    # Relationships
    event = db.relationship('Event', back_populates='regions')
    territories = db.relationship('Territory', back_populates='region', cascade='all, delete-orphan')

    def serialize(self):
        data = Serializer.serialize(self)
        data['green_logged_teams'] = [str(t) for t in (self.green_logged_teams or [])]
        return data


class Territory(db.Model, Serializer):
    __tablename__ = 'territories'
    __table_args__ = {'schema': 'new_stability'}

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    region_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.regions.id', ondelete='CASCADE'), nullable=False)
    name = db.Column(db.String(255), nullable=False)
    tier = db.Column(db.String(50), nullable=True)
    challenge_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.challenges.id', ondelete='SET NULL'), nullable=True, unique=True)
    controlling_team_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.teams.id', ondelete='SET NULL'), nullable=True)
    display_order = db.Column(db.Integer, nullable=True)
    offset_x = db.Column(db.Integer, nullable=True)
    offset_y = db.Column(db.Integer, nullable=True)
    polygon_points = db.Column(JSONB, nullable=True)
    points = db.Column(db.Integer, nullable=False, server_default='3')
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))

    # Relationships
    region = db.relationship('Region', back_populates='territories')
    challenge = db.relationship('Challenge', backref=db.backref('territory', uselist=False))

    def serialize(self):
        return Serializer.serialize(self)


# =========================================
# BOSS OF THE WEEK EVENT MODELS
# =========================================

class BotwBoss(db.Model, Serializer):
    """One boss within a boss of the week event.

    An event can run several bosses at once (a DT2 week covers all four awakened
    bosses). Each boss anchors a container challenge whose children are the KC
    challenge and one challenge per configured drop — the same way
    Territory.challenge_id anchors conquest challenges.

    `name` is what Dink calls the kill (Sol Heredit). The drop list is supplied
    when the boss is created rather than derived from the collection log.
    """
    __tablename__ = 'botw_bosses'
    __table_args__ = {'schema': 'new_stability'}

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.events.id', ondelete='CASCADE'), nullable=False)
    name = db.Column(db.String(255), nullable=False)
    image_url = db.Column(db.String(512), nullable=True)
    display_order = db.Column(db.Integer, nullable=True)
    challenge_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.challenges.id', ondelete='SET NULL'), nullable=True, unique=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))

    # Relationships
    challenge = db.relationship('Challenge', backref=db.backref('botw_boss', uselist=False))

    def serialize(self):
        return Serializer.serialize(self)


# =========================================
# BINGO PLATINUM MODELS
# =========================================

class BingoPlatinum(db.Model, Serializer):
    """An extra challenge on one bingo line, or on the whole board (the blackout).

    challenge_id anchors a challenge tree the way Territory.challenge_id does, so
    its challenges have no task. Progress counts from the start of the event, but
    a team is only awarded the platinum once every tile it covers is silver.
    """
    __tablename__ = 'bingo_platinums'
    __table_args__ = (
        db.UniqueConstraint('event_id', 'kind', 'line_index', name='bingo_platinums_unique_line_per_event'),
        {'schema': 'new_stability'}
    )

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.events.id', ondelete='CASCADE'), nullable=False)
    kind = db.Column(db.String(10), nullable=False)  # 'row', 'column' or 'board'
    line_index = db.Column(db.Integer, nullable=False, default=0)  # 0-4; always 0 for the board
    name = db.Column(db.String(255), nullable=False)
    points = db.Column(db.Integer, nullable=False)
    challenge_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.challenges.id', ondelete='CASCADE'), nullable=False, unique=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))

    challenge = db.relationship('Challenge')

    def tile_indices(self) -> list[int]:
        if self.kind == 'row':
            return [self.line_index * 5 + i for i in range(5)]
        if self.kind == 'column':
            return [i * 5 + self.line_index for i in range(5)]
        return list(range(25))

    def serialize(self):
        return Serializer.serialize(self)


class BingoPlatinumAward(db.Model, Serializer):
    """A team earned a platinum. The unique constraint is what stops the points being paid twice."""
    __tablename__ = 'bingo_platinum_awards'
    __table_args__ = (
        db.UniqueConstraint('platinum_id', 'team_id', name='bingo_platinum_awards_unique_team'),
        {'schema': 'new_stability'}
    )

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, server_default=db.text('gen_random_uuid()'))
    platinum_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.bingo_platinums.id', ondelete='CASCADE'), nullable=False)
    team_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.teams.id', ondelete='CASCADE'), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, server_default=db.text('NOW()'))

    def serialize(self):
        return Serializer.serialize(self)


# =========================================
# COLLECTION LOG RACE EVENT MODELS
# =========================================

class ClogSlot(db.Model, Serializer):
    """One collection log slot within a collection log race event.

    A slot's identity is its OSRS item_id, not its page: an item that appears on
    several boss pages (Dragon pickaxe, Awakener's orb) is one slot, scored once.
    `page`/`page_order`/`sequence` are the display home only and never affect
    scoring — the board draws the slot on every page the game lists it on, which
    clog_service.slot_placements reads back from the catalog at request time.

    The catalog fields are copied from CollectionLogItem rather than joined,
    because scripts/seed_collection_log.py truncates and re-inserts that table on
    every run — a join would let a re-seed move a running event's slots.

    challenge_id anchors the scoring challenge the way Territory.challenge_id and
    BotwBoss.challenge_id do. Points live on that Challenge's `value`.
    """
    __tablename__ = 'clog_slots'
    __table_args__ = (
        db.UniqueConstraint('event_id', 'item_id', name='clog_slots_unique_item_per_event'),
        db.Index('idx_clog_slots_event', 'event_id'),
        {'schema': 'new_stability'}
    )

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.events.id', ondelete='CASCADE'), nullable=False)
    item_id = db.Column(db.Integer, nullable=False)
    name = db.Column(db.String(255), nullable=False)
    category = db.Column(db.String(50), nullable=False)
    page = db.Column(db.String(255), nullable=False)
    page_order = db.Column(db.Integer, nullable=False, default=0)
    sequence = db.Column(db.Integer, nullable=False, default=0)
    image_url = db.Column(db.String(512))
    challenge_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.challenges.id', ondelete='SET NULL'), nullable=True, unique=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))

    challenge = db.relationship('Challenge', backref=db.backref('clog_slot', uselist=False))

    def serialize(self):
        return Serializer.serialize(self)


class EventLog(db.Model, Serializer):
    __tablename__ = 'event_logs'
    __table_args__ = (
        db.Index('idx_event_logs_event_created', 'event_id', 'created_at'),
        db.Index('idx_event_logs_event_type', 'event_id', 'type'),
        db.Index('idx_event_logs_entity', 'entity_id', 'type'),
        {'schema': 'new_stability'}
    )

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.events.id', ondelete='CASCADE'), nullable=False)
    team_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.teams.id', ondelete='CASCADE'), nullable=False)
    type = db.Column(db.String(50), nullable=False)
    entity_type = db.Column(db.String(50), nullable=True)
    entity_id = db.Column(UUID(as_uuid=True), nullable=True)
    meta = db.Column(JSONB, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))

    def serialize(self):
        return Serializer.serialize(self)


# =========================================
# RAIDS EVENT MODELS (Raid Forever)
# =========================================
#
# A raids event scores teams on raid clears and raid purples. Unlike the other
# v2 types it does not hang progress off Challenge/ChallengeStatus: one clear
# credits every teammate in the party at once, and a drop can carry a bounty,
# neither of which a per-challenge counter can express. Point values live on the
# rule rows and standings are summed at read time, so an edit mid-event
# corrects every score already earned.

class RaidKcRule(db.Model, Serializer):
    """One scoring raid mode: its Dink KC trigger and base points per player."""
    __tablename__ = 'raid_kc_rules'
    __table_args__ = (
        db.UniqueConstraint('event_id', 'trigger_id', name='raid_kc_rules_unique_trigger'),
        {'schema': 'new_stability'}
    )

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.events.id', ondelete='CASCADE'), nullable=False, index=True)
    raid = db.Column(db.String(20), nullable=False)  # 'cox', 'tob', 'toa', 'tfa'
    mode = db.Column(db.String(50), nullable=False)
    trigger_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.triggers.id', ondelete='RESTRICT'), nullable=False)
    points = db.Column(db.Integer, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))

    trigger = db.relationship('Trigger')

    def serialize(self):
        return Serializer.serialize(self)


class RaidDropRule(db.Model, Serializer):
    """One scoring raid unique and what it is worth to the recipient's team."""
    __tablename__ = 'raid_drop_rules'
    __table_args__ = (
        db.UniqueConstraint('event_id', 'trigger_id', name='raid_drop_rules_unique_trigger'),
        {'schema': 'new_stability'}
    )

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.events.id', ondelete='CASCADE'), nullable=False, index=True)
    raid = db.Column(db.String(20), nullable=False)
    trigger_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.triggers.id', ondelete='RESTRICT'), nullable=False)
    points = db.Column(db.Integer, nullable=False)
    display_order = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))

    trigger = db.relationship('Trigger')

    def serialize(self):
        return Serializer.serialize(self)


class RaidBountyWindow(db.Model, Serializer):
    """A six-hour slot during which one raid is featured for the purple bounty."""
    __tablename__ = 'raid_bounty_windows'
    __table_args__ = (
        db.UniqueConstraint('event_id', 'sequence', name='raid_bounty_windows_unique_sequence'),
        {'schema': 'new_stability'}
    )

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.events.id', ondelete='CASCADE'), nullable=False, index=True)
    sequence = db.Column(db.Integer, nullable=False)
    raid = db.Column(db.String(20), nullable=False)
    starts_at = db.Column(db.DateTime(timezone=True), nullable=False)
    ends_at = db.Column(db.DateTime(timezone=True), nullable=False)

    def serialize(self):
        return Serializer.serialize(self)


class RaidClear(db.Model, Serializer):
    """One raid completion, however many party members reported it.

    `party` is the normalised union of every party list that was folded into
    this clear, so a teammate without Dink still gets credited as long as anyone
    in the party submitted.
    """
    __tablename__ = 'raid_clears'
    __table_args__ = (
        db.Index('idx_raid_clears_lookup', 'event_id', 'kc_rule_id', 'completed_at'),
        {'schema': 'new_stability'}
    )

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.events.id', ondelete='CASCADE'), nullable=False)
    kc_rule_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.raid_kc_rules.id', ondelete='CASCADE'), nullable=False)
    raid = db.Column(db.String(20), nullable=False)
    party = db.Column(ARRAY(db.String), nullable=False, server_default='{}')
    completed_at = db.Column(db.DateTime(timezone=True), nullable=False)

    def serialize(self):
        return Serializer.serialize(self)


class RaidClearSubmission(db.Model, Serializer):
    """Which Dink submissions were folded into a clear. Makes replays no-ops."""
    __tablename__ = 'raid_clear_submissions'
    __table_args__ = {'schema': 'new_stability'}

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    clear_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.raid_clears.id', ondelete='CASCADE'), nullable=False, index=True)
    action_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.actions.id', ondelete='CASCADE'), nullable=False, unique=True)


class RaidClearCredit(db.Model, Serializer):
    """A teammate who was on a clear. Base points + party bonus per credit."""
    __tablename__ = 'raid_clear_credits'
    __table_args__ = (
        db.UniqueConstraint('clear_id', 'user_id', name='raid_clear_credits_unique_player'),
        {'schema': 'new_stability'}
    )

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    clear_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.raid_clears.id', ondelete='CASCADE'), nullable=False, index=True)
    team_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.teams.id', ondelete='CASCADE'), nullable=False)
    user_id = db.Column(UUID(as_uuid=True), db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)


class RaidDrop(db.Model, Serializer):
    """A scoring unique, credited to the recipient's team.

    `bounty_window_id` is set when this drop claimed that window's bounty for the
    team; the partial unique index makes a second claim impossible.
    """
    __tablename__ = 'raid_drops'
    __table_args__ = (
        db.UniqueConstraint('action_id', 'drop_rule_id', name='raid_drops_unique_action'),
        db.Index('raid_drops_one_bounty_per_team', 'bounty_window_id', 'team_id', unique=True,
                 postgresql_where=db.text('bounty_window_id IS NOT NULL')),
        {'schema': 'new_stability'}
    )

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.events.id', ondelete='CASCADE'), nullable=False, index=True)
    drop_rule_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.raid_drop_rules.id', ondelete='CASCADE'), nullable=False)
    team_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.teams.id', ondelete='CASCADE'), nullable=False)
    user_id = db.Column(UUID(as_uuid=True), db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    action_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.actions.id', ondelete='CASCADE'), nullable=False)
    bounty_window_id = db.Column(UUID(as_uuid=True), db.ForeignKey('new_stability.raid_bounty_windows.id', ondelete='SET NULL'), nullable=True)
    teammates_in_party = db.Column(db.Integer, nullable=False, default=1)
    img_path = db.Column(db.String(512))
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))
