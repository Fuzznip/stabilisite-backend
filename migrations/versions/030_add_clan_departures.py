"""Track clan members who left the Discord server until staff remove them in-game

A member who leaves the server is removed from the clan on the site straight
away. A row here stays pending until staff confirm the in-game removal.

Revision ID: f7a8b9c0d1e2
Revises: e6f7a8b9c0d1
Create Date: 2026-12-14

"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = 'f7a8b9c0d1e2'
down_revision = 'e6f7a8b9c0d1'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'clan_departures',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('discord_id', sa.String(), nullable=False),
        sa.Column('runescape_name', sa.String(), nullable=False),
        sa.Column('alt_names', postgresql.ARRAY(sa.String()), nullable=False),
        sa.Column('previous_rank', sa.String(), nullable=True),
        sa.Column('left_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('discord_message_id', sa.String(), nullable=True),
        sa.Column('actioned_by', sa.String(), nullable=True),
        sa.Column('actioned_at', sa.DateTime(timezone=True), nullable=True),
    )


def downgrade():
    op.drop_table('clan_departures')
