"""Vouching no longer puts a board member on the trial

A vouch used to add its author to the trial's volunteers without telling the
bot, so they had no access to the channel and could not join to get it, and the
trialist could see them listed. Take those entries out of open trials: anyone
whose last move was not a join. Their vouches stay, and they can now join.

Revision ID: d1f2a3b4c5e6
Revises: 8b3e6f1d2c40
Create Date: 2026-12-23

"""
from alembic import op

revision = 'd1f2a3b4c5e6'
down_revision = '8b3e6f1d2c40'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        DELETE FROM new_stability.trial_board_assignments s
        USING new_stability.trial_board_trials t
        WHERE t.id = s.trial AND t.status NOT IN ('closed', 'cancelled')
          AND EXISTS (SELECT 1 FROM new_stability.trial_board_feedback f
                      WHERE f.trial = s.trial AND f.author = s.user_id)
          AND COALESCE((SELECT a.action FROM new_stability.trial_board_audit a
                        WHERE a.trial = s.trial AND a.actor = s.user_id AND a.action IN ('join', 'leave')
                        ORDER BY a.id DESC LIMIT 1), 'leave') <> 'join'
    """)


def downgrade():
    pass   # nothing to restore: the vouches themselves were not touched
