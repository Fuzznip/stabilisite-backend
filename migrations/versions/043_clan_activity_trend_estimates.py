"""Cache pre-launch rolling counts separately from measured daily reports."""

from alembic import op
import sqlalchemy as sa

revision = "ad7b71a61b43"
down_revision = "ac8e294c5a42"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "clan_activity_trend_estimates",
        sa.Column("report_date", sa.Date(), primary_key=True),
        sa.Column("days", sa.SmallInteger(), primary_key=True),
        sa.Column("active_members", sa.Integer()),
    )


def downgrade():
    op.drop_table("clan_activity_trend_estimates")
