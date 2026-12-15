"""Queue diary, raid tier and rank applications for one batched staff ping

Staff used to be pinged once per application. Submissions now wait in this
table and go out together in an hourly digest.

Revision ID: d5e6f7a8b9c0
Revises: c4d5e6f7a8b9
Create Date: 2026-12-14

"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = 'd5e6f7a8b9c0'
down_revision = 'c4d5e6f7a8b9'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'application_staff_pings',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('kind', sa.String(), nullable=False),
        sa.Column('application_id', sa.String(), nullable=False),
        sa.Column('runescape_name', sa.String(), nullable=False),
        sa.Column('detail', sa.String(), nullable=False),
        sa.Column('queued_at', sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table('application_staff_pings')
