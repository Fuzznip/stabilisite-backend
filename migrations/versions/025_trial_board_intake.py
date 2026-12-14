"""Applications remember their private Discord channel

The trial that starts when an application is accepted uses this channel.

Revision ID: a2b3c4d5e6f7
Revises: f1a2b3c4d5e6
Create Date: 2026-12-13

"""
from alembic import op
import sqlalchemy as sa

revision = 'a2b3c4d5e6f7'
down_revision = 'f1a2b3c4d5e6'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('applications', sa.Column('discord_channel_id', sa.String(32), nullable=True))


def downgrade():
    op.drop_column('applications', 'discord_channel_id')
