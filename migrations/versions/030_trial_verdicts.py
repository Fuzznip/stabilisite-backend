"""Trial verdicts that carry themselves out

Closing a trial used to record an outcome and nothing else. A verdict now tells
the trialist in their channel, changes their rank (out of the clan on a failed
trial, Quester at the deadline on an approved one), and a day later the channel
is saved as a transcript and deleted. These columns hold the reason staff gave
and what the verdict still has left to do.

Revision ID: f7a8b9c0d1e2
Revises: e6f7a8b9c0d1
Create Date: 2026-12-15

"""
from alembic import op
import sqlalchemy as sa

revision = 'f7a8b9c0d1e2'
down_revision = 'e6f7a8b9c0d1'
branch_labels = None
depends_on = None

SCHEMA = 'new_stability'
COLUMNS = (('reason', sa.Text()), ('closed_at', sa.BigInteger()),
           ('membership', sa.String(16)), ('archive_at', sa.BigInteger()))


def upgrade():
    for name, kind in COLUMNS:
        op.add_column('trial_board_trials', sa.Column(name, kind, nullable=True), schema=SCHEMA)


def downgrade():
    for name, _ in reversed(COLUMNS):
        op.drop_column('trial_board_trials', name, schema=SCHEMA)
