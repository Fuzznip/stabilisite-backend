"""Trial board settings staff can edit on the website

The channels, roles and reminder timings were TRIAL_BOARD_* environment
variables on the backend plus a TOML file on the bot that had to match. They
now live in one row here, which both read. The row is filled in from those
variables the first time it is needed, so nothing has to be re-entered.

Revision ID: e6f7a8b9c0d1
Revises: d5e6f7a8b9c0
Create Date: 2026-12-14

"""
from alembic import op
import sqlalchemy as sa

revision = 'e6f7a8b9c0d1'
down_revision = 'd5e6f7a8b9c0'
branch_labels = None
depends_on = None

SCHEMA = 'new_stability'


def upgrade():
    op.create_table('trial_board_config',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('queue_channel_id', sa.BigInteger(), nullable=False),
        sa.Column('staff_channel_id', sa.BigInteger(), nullable=False),
        sa.Column('staff_role_ids', sa.Text(), nullable=False),
        sa.Column('volunteer_role_ids', sa.Text(), nullable=False),
        sa.Column('trial_days', sa.Integer(), nullable=False),
        sa.Column('quiet_days', sa.Integer(), nullable=False),
        sa.Column('vouch_days', sa.Integer(), nullable=False),
        sa.Column('closing_days', sa.Integer(), nullable=False),
        sa.Column('unclaimed_days', sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        schema=SCHEMA)


def downgrade():
    op.drop_table('trial_board_config', schema=SCHEMA)
