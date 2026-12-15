"""Mirror the in-game clan roster from Wise Old Man

clan_accounts holds every account that is or was in the clan, keyed on the
Wise Old Man player id; clan_roster_events records joins, leaves, name changes
and alt-rank changes so staff can be told about them.

Revision ID: b9c0d1e2f3a4
Revises: a8b9c0d1e2f3
Create Date: 2026-12-14

"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = 'b9c0d1e2f3a4'
down_revision = 'a8b9c0d1e2f3'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'clan_accounts',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('wom_player_id', sa.Integer(), nullable=False, unique=True),
        sa.Column('rsn', sa.String(), nullable=False),
        sa.Column('role', sa.String(), nullable=False),
        sa.Column('user_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
        sa.Column('in_clan', sa.Boolean(), nullable=False),
        sa.Column('first_seen_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('left_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index('ix_clan_accounts_user_id', 'clan_accounts', ['user_id'])

    op.create_table(
        'clan_roster_events',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('account_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('clan_accounts.id', ondelete='CASCADE'), nullable=False),
        sa.Column('type', sa.String(), nullable=False),
        sa.Column('rsn', sa.String(), nullable=False),
        sa.Column('old_rsn', sa.String(), nullable=True),
        sa.Column('is_alt', sa.Boolean(), nullable=False),
        sa.Column('user_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('notified_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index('ix_clan_roster_events_created_at', 'clan_roster_events', ['created_at'])


def downgrade():
    op.drop_table('clan_roster_events')
    op.drop_table('clan_accounts')
