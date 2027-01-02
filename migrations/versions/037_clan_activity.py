"""Store the clan activity snapshots and daily reports."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "a1c42e87b736"
down_revision = "d1f2a3b4c5e6"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "clan_activity_snapshots",
        sa.Column("player_id", sa.Integer(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("metrics", JSONB(), nullable=False),
        sa.PrimaryKeyConstraint("player_id", "observed_at"),
    )
    op.create_table(
        "clan_activity_reports",
        sa.Column("report_date", sa.Date(), primary_key=True),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("roster_count", sa.Integer(), nullable=False),
        sa.Column("fresh_snapshots", sa.Integer(), nullable=False),
        sa.Column("windows", JSONB(), nullable=False),
    )


def downgrade():
    op.drop_table("clan_activity_reports")
    op.drop_table("clan_activity_snapshots")
