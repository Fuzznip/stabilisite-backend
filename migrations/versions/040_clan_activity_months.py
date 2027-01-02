"""Store monthly WOM gains separately from daily member observations."""

from alembic import op
import sqlalchemy as sa

revision = "709cdbe48017"
down_revision = "fbd8a59fc173"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "clan_activity_months",
        sa.Column("month", sa.Date(), primary_key=True),
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("active_members", sa.Integer()),
        sa.Column("comparable_accounts", sa.Integer(), nullable=False),
        sa.Column("eligible_accounts", sa.Integer(), nullable=False),
        sa.Column("ehp", sa.Numeric(14, 2)),
        sa.Column("ehb", sa.Numeric(14, 2)),
    )


def downgrade():
    op.drop_table("clan_activity_months")
