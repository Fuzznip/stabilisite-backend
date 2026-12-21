"""Bound Discord and Hiscores searches after Turnstile."""
from alembic import op
import sqlalchemy as sa

revision = "29a325ec4b15"
down_revision = "8c427aab91d2"
branch_labels = depends_on = None


def upgrade():
    for name in ("searches", "lookups"):
        op.add_column("verification_attempts", sa.Column(name, sa.Integer, nullable=False, server_default="0"))


def downgrade():
    for name in ("lookups", "searches"):
        op.drop_column("verification_attempts", name)
