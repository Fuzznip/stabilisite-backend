"""Trial starts on application acceptance: remember the application channel

Applications keep the private Discord channel created for them, and a trial may
exist without one (the applicant is then messaged directly).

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
    op.alter_column('trial_board_trials', 'channel', existing_type=sa.BigInteger(), nullable=True,
                    schema='new_stability')
    op.alter_column('trial_board_requests', 'channel', existing_type=sa.BigInteger(), nullable=True,
                    schema='new_stability')


def downgrade():
    # Trials without a channel cannot be represented by the older schema.
    op.execute("DELETE FROM new_stability.trial_board_requests WHERE channel IS NULL")
    op.alter_column('trial_board_requests', 'channel', existing_type=sa.BigInteger(), nullable=False,
                    schema='new_stability')
    op.execute("UPDATE new_stability.trial_board_trials SET channel = 0 WHERE channel IS NULL")
    op.alter_column('trial_board_trials', 'channel', existing_type=sa.BigInteger(), nullable=False,
                    schema='new_stability')
    op.drop_column('applications', 'discord_channel_id')
