"""Allow the daily collector to publish a complete set of rolling rankings."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "5ac38e2f6d41"
down_revision = "709cdbe48017"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("clan_activity_reports", sa.Column("rankings", JSONB()))


def downgrade():
    op.drop_column("clan_activity_reports", "rankings")
