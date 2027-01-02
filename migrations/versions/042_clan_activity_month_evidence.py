"""Cache monthly WOM member evidence, including aligned partial YTD months."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "ac8e294c5a42"
down_revision = "5ac38e2f6d41"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "clan_activity_month_evidence",
        sa.Column("month", sa.Date(), primary_key=True),
        sa.Column("aligned_ytd", sa.Boolean(), primary_key=True),
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("data", JSONB(), nullable=False),
    )


def downgrade():
    op.drop_table("clan_activity_month_evidence")
