"""Trial board runs unless staff stop it, and records what is blocking the bot

The board used to be created paused and the bot paused it again whenever it
found a channel problem, so staff had to resume it by hand. It now starts
running; pausing is only staff's own emergency stop on the website. A channel
or configuration problem the bot finds is stored here for the website to show,
and clears by itself once fixed.

Revision ID: c4d5e6f7a8b9
Revises: b3c4d5e6f7a8
Create Date: 2026-12-14

"""
from alembic import op
import sqlalchemy as sa

revision = 'c4d5e6f7a8b9'
down_revision = 'b3c4d5e6f7a8'
branch_labels = None
depends_on = None

SCHEMA = 'new_stability'


def upgrade():
    op.add_column('trial_board_state', sa.Column('problem', sa.String(300), nullable=True), schema=SCHEMA)
    op.alter_column('trial_board_state', 'paused', existing_type=sa.Boolean(), server_default=sa.false(),
                    existing_nullable=False, schema=SCHEMA)
    # Any pause so far came from the old default or the bot, not from a staff decision.
    op.execute(sa.table('trial_board_state', sa.column('paused'), schema=SCHEMA).update().values(paused=False))


def downgrade():
    op.alter_column('trial_board_state', 'paused', existing_type=sa.Boolean(), server_default=sa.true(),
                    existing_nullable=False, schema=SCHEMA)
    op.drop_column('trial_board_state', 'problem', schema=SCHEMA)
