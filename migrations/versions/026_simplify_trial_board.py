"""Trial board without scheduling: volunteers attach to a trial and vouch

Trialists and board members arrange sessions themselves in the trial's Discord
channel, so availability windows, offers, bookings and capacity all go. A trial
gains a list of volunteers, and tracks channel activity for reminders. The
feature has never been enabled, so the tables being reshaped are empty.

Revision ID: b3c4d5e6f7a8
Revises: a2b3c4d5e6f7
Create Date: 2026-12-13

"""
from alembic import op
import sqlalchemy as sa

revision = 'b3c4d5e6f7a8'
down_revision = 'a2b3c4d5e6f7'
branch_labels = None
depends_on = None

SCHEMA = 'new_stability'
TRIAL_COLUMNS = ('board', 'windows', 'zone', 'duration', 'owner', 'start', 'end', 'proposal_expires')
VOLUNTEER_COLUMNS = ('board', 'active', 'capacity', 'windows', 'zone', 'offered')


def upgrade():
    op.create_table('trial_board_assignments',
        sa.Column('trial', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.BigInteger(), nullable=False),
        sa.Column('created', sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(['trial'], [f'{SCHEMA}.trial_board_trials.id']),
        sa.PrimaryKeyConstraint('trial', 'user_id'),
        schema=SCHEMA)
    for column in TRIAL_COLUMNS:
        op.drop_column('trial_board_trials', column, schema=SCHEMA)
    op.add_column('trial_board_trials', sa.Column('last_activity', sa.BigInteger(), nullable=True), schema=SCHEMA)
    op.add_column('trial_board_trials', sa.Column('nudged', sa.BigInteger(), nullable=True), schema=SCHEMA)
    op.alter_column('trial_board_trials', 'channel', existing_type=sa.BigInteger(), nullable=True, schema=SCHEMA)
    op.alter_column('trial_board_trials', 'status', existing_type=sa.String(20), server_default='open',
                    existing_nullable=False, schema=SCHEMA)
    for column in VOLUNTEER_COLUMNS:
        op.drop_column('trial_board_volunteers', column, schema=SCHEMA)
    op.drop_column('trial_board_requests', 'board', schema=SCHEMA)
    op.drop_column('trial_board_requests', 'duration', schema=SCHEMA)
    op.alter_column('trial_board_requests', 'channel', existing_type=sa.BigInteger(), nullable=True, schema=SCHEMA)


def downgrade():
    # The older shape cannot hold trials made under this one, so they are removed.
    for table in ('trial_board_assignments', 'trial_board_feedback', 'trial_board_jobs',
                  'trial_board_requests', 'trial_board_audit', 'trial_board_trials'):
        op.execute(sa.table(table, schema=SCHEMA).delete())
    op.alter_column('trial_board_requests', 'channel', existing_type=sa.BigInteger(), nullable=False, schema=SCHEMA)
    op.add_column('trial_board_requests', sa.Column('duration', sa.Integer(), nullable=False), schema=SCHEMA)
    op.add_column('trial_board_requests', sa.Column('board', sa.String(16), nullable=False), schema=SCHEMA)
    op.add_column('trial_board_volunteers', sa.Column('offered', sa.BigInteger(), server_default='0', nullable=False), schema=SCHEMA)
    op.add_column('trial_board_volunteers', sa.Column('zone', sa.String(80), server_default='UTC', nullable=False), schema=SCHEMA)
    op.add_column('trial_board_volunteers', sa.Column('windows', sa.Text(), server_default='[]', nullable=False), schema=SCHEMA)
    op.add_column('trial_board_volunteers', sa.Column('capacity', sa.Integer(), server_default='2', nullable=False), schema=SCHEMA)
    op.add_column('trial_board_volunteers', sa.Column('active', sa.Boolean(), server_default=sa.false(), nullable=False), schema=SCHEMA)
    op.add_column('trial_board_volunteers', sa.Column('board', sa.String(16), server_default='normal', nullable=False), schema=SCHEMA)
    op.alter_column('trial_board_trials', 'status', existing_type=sa.String(20), server_default='availability',
                    existing_nullable=False, schema=SCHEMA)
    op.alter_column('trial_board_trials', 'channel', existing_type=sa.BigInteger(), nullable=False, schema=SCHEMA)
    op.drop_column('trial_board_trials', 'nudged', schema=SCHEMA)
    op.drop_column('trial_board_trials', 'last_activity', schema=SCHEMA)
    op.add_column('trial_board_trials', sa.Column('proposal_expires', sa.BigInteger(), nullable=True), schema=SCHEMA)
    op.add_column('trial_board_trials', sa.Column('end', sa.BigInteger(), nullable=True), schema=SCHEMA)
    op.add_column('trial_board_trials', sa.Column('start', sa.BigInteger(), nullable=True), schema=SCHEMA)
    op.add_column('trial_board_trials', sa.Column('owner', sa.BigInteger(), nullable=True), schema=SCHEMA)
    op.add_column('trial_board_trials', sa.Column('duration', sa.Integer(), server_default='3600', nullable=False), schema=SCHEMA)
    op.add_column('trial_board_trials', sa.Column('zone', sa.String(80), server_default='UTC', nullable=False), schema=SCHEMA)
    op.add_column('trial_board_trials', sa.Column('windows', sa.Text(), server_default='[]', nullable=False), schema=SCHEMA)
    op.add_column('trial_board_trials', sa.Column('board', sa.String(16), server_default='normal', nullable=False), schema=SCHEMA)
    op.drop_table('trial_board_assignments', schema=SCHEMA)
