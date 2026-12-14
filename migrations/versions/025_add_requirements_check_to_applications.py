"""Add the requirements check and Discord channel to clan applications

The result of the minimum-requirements check made against the hiscores when
an application is submitted, and the ID of the applicant's application
channel so they can be added to it once staff accept.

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
    op.add_column('applications', sa.Column('meets_requirements', sa.Boolean(), nullable=True))
    op.add_column('applications', sa.Column('total_level', sa.Integer(), nullable=True))
    op.add_column('applications', sa.Column('combat_level', sa.Integer(), nullable=True))
    op.add_column('applications', sa.Column('discord_channel_id', sa.String(), nullable=True))


def downgrade():
    op.drop_column('applications', 'discord_channel_id')
    op.drop_column('applications', 'combat_level')
    op.drop_column('applications', 'total_level')
    op.drop_column('applications', 'meets_requirements')
