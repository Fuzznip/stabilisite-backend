"""Backend-owned trial tables. Discord snowflakes are 64-bit integers.

A trial is deliberately light: it opens when an application is accepted, board
members attach themselves to it, they and the trialist arrange everything in
the trialist's Discord channel, and board members leave vouches for staff.
"""
import sqlalchemy as sa

metadata = sa.MetaData(schema='new_stability')

state = sa.Table('trial_board_state', metadata,
    sa.Column('id', sa.Integer, primary_key=True),
    # Staff's emergency stop, set from the website. The board runs unless they press it.
    sa.Column('paused', sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column('worker', sa.String(64)), sa.Column('expires', sa.BigInteger),
    # What is stopping the bot from sending, as it last reported; null when all is well.
    sa.Column('problem', sa.String(300)))
# Staff's settings, edited on the website. One row; absent until first saved or
# seeded from the TRIAL_BOARD_* environment variables. Role lists are JSON arrays.
config = sa.Table('trial_board_config', metadata,
    sa.Column('id', sa.Integer, primary_key=True),
    sa.Column('queue_channel_id', sa.BigInteger, nullable=False),
    sa.Column('staff_channel_id', sa.BigInteger, nullable=False),
    sa.Column('staff_role_ids', sa.Text, nullable=False),
    sa.Column('volunteer_role_ids', sa.Text, nullable=False),
    sa.Column('trial_days', sa.Integer, nullable=False),
    sa.Column('quiet_days', sa.Integer, nullable=False),
    sa.Column('vouch_days', sa.Integer, nullable=False),
    sa.Column('closing_days', sa.Integer, nullable=False),
    sa.Column('unclaimed_days', sa.Integer, nullable=False))
# Everyone holding the Discord trial board role, as last reported by the bot.
volunteers = sa.Table('trial_board_volunteers', metadata,
    sa.Column('user_id', sa.BigInteger, primary_key=True),
    sa.Column('approved', sa.Boolean, nullable=False, server_default=sa.true()))
trials = sa.Table('trial_board_trials', metadata,
    sa.Column('id', sa.Integer, primary_key=True),
    sa.Column('applicant', sa.BigInteger, nullable=False),
    # Null when the trialist has no known private channel; they are messaged directly.
    sa.Column('channel', sa.BigInteger),
    sa.Column('status', sa.String(20), nullable=False, server_default='open'),
    sa.Column('created', sa.BigInteger, nullable=False),
    sa.Column('deadline', sa.BigInteger, nullable=False),
    sa.Column('revision', sa.Integer, nullable=False, server_default='1'),
    sa.Column('card', sa.BigInteger), sa.Column('outcome', sa.String(16)),
    # Last time a person wrote in the trial channel, and the last quiet reminder.
    sa.Column('last_activity', sa.BigInteger), sa.Column('nudged', sa.BigInteger),
    # The verdict: when staff gave it and, for a failed trial, why (the trialist is shown this).
    sa.Column('reason', sa.Text), sa.Column('closed_at', sa.BigInteger),
    # The rank change the verdict still owes: 'remove' (failed, leaves the clan now)
    # or 'promote' (approved, becomes a Quester at the deadline). Null once done.
    sa.Column('membership', sa.String(16)),
    # When the trial channel is due to be saved as a transcript and deleted. Null
    # until the verdict has fully played out, and again once that is queued.
    sa.Column('archive_at', sa.BigInteger))
sa.Index('uq_trial_board_active_applicant', trials.c.applicant, unique=True,
         postgresql_where=trials.c.status.not_in(['closed', 'cancelled']),
         sqlite_where=trials.c.status.not_in(['closed', 'cancelled']))
# Board members who said they will help with a trial.
assignments = sa.Table('trial_board_assignments', metadata,
    sa.Column('trial', sa.Integer, sa.ForeignKey(trials.c.id), primary_key=True),
    sa.Column('user_id', sa.BigInteger, primary_key=True),
    sa.Column('created', sa.BigInteger, nullable=False))
# A vouch: one board member's private note to staff about a trialist.
feedback = sa.Table('trial_board_feedback', metadata,
    sa.Column('id', sa.Integer, primary_key=True),
    sa.Column('trial', sa.Integer, sa.ForeignKey(trials.c.id), nullable=False),
    sa.Column('author', sa.BigInteger, nullable=False),
    sa.Column('recommendation', sa.String(16), nullable=False),
    sa.Column('notes', sa.Text, nullable=False),
    sa.Column('created', sa.BigInteger, nullable=False),
    sa.UniqueConstraint('trial', 'author', name='uq_trial_board_feedback_author'))
jobs = sa.Table('trial_board_jobs', metadata,
    sa.Column('id', sa.Integer, primary_key=True),
    sa.Column('dedupe', sa.String(180), unique=True, nullable=False),
    sa.Column('trial', sa.Integer, sa.ForeignKey(trials.c.id), nullable=False),
    sa.Column('revision', sa.Integer, nullable=False),
    sa.Column('kind', sa.String(20), nullable=False),
    sa.Column('data', sa.Text, nullable=False),
    sa.Column('status', sa.String(20), nullable=False, server_default='pending'),
    sa.Column('message', sa.BigInteger), sa.Column('channel', sa.BigInteger),
    sa.Column('created', sa.BigInteger, nullable=False), sa.Column('error', sa.String(120)),
    sa.Column('claim_token', sa.String(64)), sa.Column('claimed_at', sa.BigInteger))
sa.Index('ix_trial_board_pending_jobs', jobs.c.status, jobs.c.id)
audit = sa.Table('trial_board_audit', metadata,
    sa.Column('id', sa.Integer, primary_key=True), sa.Column('actor', sa.BigInteger),
    sa.Column('action', sa.String(60), nullable=False), sa.Column('trial', sa.Integer),
    sa.Column('created', sa.BigInteger, nullable=False))
requests = sa.Table('trial_board_requests', metadata,
    sa.Column('request_key', sa.String(100), primary_key=True),
    sa.Column('applicant', sa.BigInteger, nullable=False),
    sa.Column('channel', sa.BigInteger),
    sa.Column('trial', sa.Integer, sa.ForeignKey(trials.c.id), nullable=False))
