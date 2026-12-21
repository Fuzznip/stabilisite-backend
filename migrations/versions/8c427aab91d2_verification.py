"""Record Discord verification attempts and successful referrals."""
from alembic import op
import sqlalchemy as sa

revision = "8c427aab91d2"
down_revision = "c0d1e2f3a4b5"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "verification_attempts",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("created", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False, index=True),
        sa.Column("discord_id", sa.String, nullable=False, index=True),
        sa.Column("network", sa.String, index=True),
        sa.Column("rsn", sa.String),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("source", sa.String),
        sa.Column("referrer", sa.String),
        sa.Column("channel", sa.String, unique=True),
        sa.Column("expires", sa.DateTime(timezone=True)),
    )


def downgrade():
    op.drop_table("verification_attempts")
