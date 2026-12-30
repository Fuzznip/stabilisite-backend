"""Add bingo platinum challenges and the awards teams earn from them

Revision ID: e2a3b4c5d6f7
Revises: d1f2a3b4c5e6
Create Date: 2026-12-30

"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = 'e2a3b4c5d6f7'
down_revision = 'd1f2a3b4c5e6'
branch_labels = None
depends_on = None

S = 'new_stability'


def _id():
    return sa.Column('id', UUID(as_uuid=True), primary_key=True, server_default=sa.text('gen_random_uuid()'))


def _ref(column, table, **kwargs):
    return sa.Column(column, UUID(as_uuid=True), sa.ForeignKey(f'{S}.{table}.id', ondelete='CASCADE'), nullable=False, **kwargs)


def _created_at():
    return sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('NOW()'))


def upgrade():
    op.create_table(
        'bingo_platinums', _id(), _ref('event_id', 'events'),
        sa.Column('kind', sa.String(10), nullable=False),
        sa.Column('line_index', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('name', sa.String(255), nullable=False),
        sa.Column('points', sa.Integer(), nullable=False),
        _ref('challenge_id', 'challenges', unique=True),
        _created_at(),
        sa.UniqueConstraint('event_id', 'kind', 'line_index', name='bingo_platinums_unique_line_per_event'),
        schema=S,
    )
    op.create_table(
        'bingo_platinum_awards', _id(), _ref('platinum_id', 'bingo_platinums'), _ref('team_id', 'teams'),
        _created_at(),
        sa.UniqueConstraint('platinum_id', 'team_id', name='bingo_platinum_awards_unique_team'),
        schema=S,
    )


def downgrade():
    op.drop_table('bingo_platinum_awards', schema=S)
    op.drop_table('bingo_platinums', schema=S)
