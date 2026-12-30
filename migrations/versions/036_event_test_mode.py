"""Let an event be tested before it starts

Revision ID: f3b4c5d6e7a8
Revises: e2a3b4c5d6f7
Create Date: 2026-12-30

"""
from alembic import op
import sqlalchemy as sa

revision = 'f3b4c5d6e7a8'
down_revision = 'e2a3b4c5d6f7'
branch_labels = None
depends_on = None

S = 'new_stability'


def upgrade():
    op.add_column('events', sa.Column('test_started_at', sa.DateTime(timezone=True)), schema=S)
    op.add_column('events', sa.Column('test_thread_id', sa.String(255)), schema=S)
    op.add_column('teams', sa.Column('is_test', sa.Boolean(), nullable=False, server_default=sa.false()), schema=S)


def downgrade():
    op.drop_column('teams', 'is_test', schema=S)
    op.drop_column('events', 'test_thread_id', schema=S)
    op.drop_column('events', 'test_started_at', schema=S)
