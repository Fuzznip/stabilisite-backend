"""Add party to actions

Stores the RSNs from Dink's extra.party (sent on KILL_COUNT / LOOT for raids:
CoX, ToB, ToA). NULL means the payload had no party; an empty array is kept
as sent.

Revision ID: d9e0f1a2b3c4
Revises: c8d9e0f1a2b3
Create Date: 2026-12-03

"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = 'd9e0f1a2b3c4'
down_revision = 'c8d9e0f1a2b3'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('actions', sa.Column('party', postgresql.ARRAY(sa.String()), nullable=True),
                  schema='new_stability')


def downgrade():
    op.drop_column('actions', 'party', schema='new_stability')
