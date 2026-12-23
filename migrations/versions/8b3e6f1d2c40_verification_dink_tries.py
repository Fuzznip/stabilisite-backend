"""Remember the last failed Dink code so the applicant sees what went wrong."""
from alembic import op
import sqlalchemy as sa

revision = "8b3e6f1d2c40"
down_revision = "5d1f0c2b7a93"
branch_labels = depends_on = None


def upgrade():
    op.add_column("verification_attempts", sa.Column("tried_code", sa.String))
    op.add_column("verification_attempts", sa.Column("tried_rsn", sa.String))


def downgrade():
    op.drop_column("verification_attempts", "tried_rsn")
    op.drop_column("verification_attempts", "tried_code")
