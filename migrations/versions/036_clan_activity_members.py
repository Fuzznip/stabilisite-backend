"""Capture member identity history and materialize comparable activity intervals."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "88742ba76e1a"
down_revision = "a1c42e87b736"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("clan_activity_snapshots", sa.Column("link_observed_at", sa.DateTime(timezone=True)))
    op.add_column("clan_activity_reports", sa.Column("member_roster", JSONB()))
    op.create_table(
        "clan_activity_intervals",
        sa.Column("player_id", sa.Integer(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("previous_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("member_id", sa.String(length=36), nullable=False),
        sa.Column("gains", JSONB(), nullable=False),
        sa.PrimaryKeyConstraint("player_id", "observed_at"),
    )
    op.create_index("ix_clan_activity_intervals_observed_at", "clan_activity_intervals", ["observed_at"])
    op.create_index("ix_clan_activity_intervals_member_id", "clan_activity_intervals", ["member_id"])


def downgrade():
    op.drop_table("clan_activity_intervals")
    op.drop_column("clan_activity_reports", "member_roster")
    op.drop_column("clan_activity_snapshots", "link_observed_at")
