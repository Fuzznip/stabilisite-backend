"""Add tables for the raids event type (Raid Forever)

Rules (KC modes and drops with their points), the featured-raid bounty
schedule, deduplicated raid clears with the teammates they credit, and scored
drops.

Revision ID: e0f1a2b3c4d5
Revises: d9e0f1a2b3c4
Create Date: 2026-12-06

"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID, ARRAY

revision = 'e0f1a2b3c4d5'
down_revision = 'd9e0f1a2b3c4'
branch_labels = None
depends_on = None

S = 'new_stability'


def _id():
    return sa.Column('id', UUID(as_uuid=True), primary_key=True, server_default=sa.text('gen_random_uuid()'))


def _event():
    return sa.Column('event_id', UUID(as_uuid=True), sa.ForeignKey(f'{S}.events.id', ondelete='CASCADE'), nullable=False)


def upgrade():
    op.create_table(
        'raid_kc_rules', _id(), _event(),
        sa.Column('raid', sa.String(20), nullable=False),
        sa.Column('mode', sa.String(50), nullable=False),
        sa.Column('trigger_id', UUID(as_uuid=True), sa.ForeignKey(f'{S}.triggers.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('points', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('NOW()')),
        sa.UniqueConstraint('event_id', 'trigger_id', name='raid_kc_rules_unique_trigger'),
        schema=S,
    )
    op.create_index('ix_new_stability_raid_kc_rules_event_id', 'raid_kc_rules', ['event_id'], schema=S)

    op.create_table(
        'raid_drop_rules', _id(), _event(),
        sa.Column('raid', sa.String(20), nullable=False),
        sa.Column('trigger_id', UUID(as_uuid=True), sa.ForeignKey(f'{S}.triggers.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('points', sa.Integer(), nullable=False),
        sa.Column('display_order', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('NOW()')),
        sa.UniqueConstraint('event_id', 'trigger_id', name='raid_drop_rules_unique_trigger'),
        schema=S,
    )
    op.create_index('ix_new_stability_raid_drop_rules_event_id', 'raid_drop_rules', ['event_id'], schema=S)

    op.create_table(
        'raid_bounty_windows', _id(), _event(),
        sa.Column('sequence', sa.Integer(), nullable=False),
        sa.Column('raid', sa.String(20), nullable=False),
        sa.Column('starts_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('ends_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('event_id', 'sequence', name='raid_bounty_windows_unique_sequence'),
        schema=S,
    )
    op.create_index('ix_new_stability_raid_bounty_windows_event_id', 'raid_bounty_windows', ['event_id'], schema=S)

    op.create_table(
        'raid_clears', _id(), _event(),
        sa.Column('kc_rule_id', UUID(as_uuid=True), sa.ForeignKey(f'{S}.raid_kc_rules.id', ondelete='CASCADE'), nullable=False),
        sa.Column('raid', sa.String(20), nullable=False),
        sa.Column('party', ARRAY(sa.String()), nullable=False, server_default='{}'),
        sa.Column('completed_at', sa.DateTime(timezone=True), nullable=False),
        schema=S,
    )
    op.create_index('idx_raid_clears_lookup', 'raid_clears', ['event_id', 'kc_rule_id', 'completed_at'], schema=S)

    op.create_table(
        'raid_clear_submissions', _id(),
        sa.Column('clear_id', UUID(as_uuid=True), sa.ForeignKey(f'{S}.raid_clears.id', ondelete='CASCADE'), nullable=False),
        sa.Column('action_id', UUID(as_uuid=True), sa.ForeignKey(f'{S}.actions.id', ondelete='CASCADE'), nullable=False, unique=True),
        schema=S,
    )
    op.create_index('ix_new_stability_raid_clear_submissions_clear_id', 'raid_clear_submissions', ['clear_id'], schema=S)

    op.create_table(
        'raid_clear_credits', _id(),
        sa.Column('clear_id', UUID(as_uuid=True), sa.ForeignKey(f'{S}.raid_clears.id', ondelete='CASCADE'), nullable=False),
        sa.Column('team_id', UUID(as_uuid=True), sa.ForeignKey(f'{S}.teams.id', ondelete='CASCADE'), nullable=False),
        sa.Column('user_id', UUID(as_uuid=True), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.UniqueConstraint('clear_id', 'user_id', name='raid_clear_credits_unique_player'),
        schema=S,
    )
    op.create_index('ix_new_stability_raid_clear_credits_clear_id', 'raid_clear_credits', ['clear_id'], schema=S)

    op.create_table(
        'raid_drops', _id(), _event(),
        sa.Column('drop_rule_id', UUID(as_uuid=True), sa.ForeignKey(f'{S}.raid_drop_rules.id', ondelete='CASCADE'), nullable=False),
        sa.Column('team_id', UUID(as_uuid=True), sa.ForeignKey(f'{S}.teams.id', ondelete='CASCADE'), nullable=False),
        sa.Column('user_id', UUID(as_uuid=True), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('action_id', UUID(as_uuid=True), sa.ForeignKey(f'{S}.actions.id', ondelete='CASCADE'), nullable=False),
        sa.Column('bounty_window_id', UUID(as_uuid=True), sa.ForeignKey(f'{S}.raid_bounty_windows.id', ondelete='SET NULL'), nullable=True),
        sa.Column('teammates_in_party', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('img_path', sa.String(512), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('NOW()')),
        sa.UniqueConstraint('action_id', 'drop_rule_id', name='raid_drops_unique_action'),
        schema=S,
    )
    op.create_index('ix_new_stability_raid_drops_event_id', 'raid_drops', ['event_id'], schema=S)
    op.create_index('raid_drops_one_bounty_per_team', 'raid_drops', ['bounty_window_id', 'team_id'],
                    unique=True, schema=S, postgresql_where=sa.text('bounty_window_id IS NOT NULL'))


def downgrade():
    for table in ('raid_drops', 'raid_clear_credits', 'raid_clear_submissions', 'raid_clears',
                  'raid_bounty_windows', 'raid_drop_rules', 'raid_kc_rules'):
        op.drop_table(table, schema=S)
