"""Remember the staff ping posted in a clan application's channel

The ID of the message that pings staff about a new application, so it can be
deleted when staff accept and the applicant is added to the channel.

Revision ID: a8b9c0d1e2f3
Revises: f7a8b9c0d1e2
Create Date: 2026-12-15

"""
from alembic import op
import sqlalchemy as sa

revision = 'a8b9c0d1e2f3'
down_revision = 'f7a8b9c0d1e2'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('applications', sa.Column('staff_ping_message_id', sa.String(), nullable=True))


def downgrade():
    op.drop_column('applications', 'staff_ping_message_id')
