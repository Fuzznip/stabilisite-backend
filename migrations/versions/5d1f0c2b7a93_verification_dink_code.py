"""Store the one-time Dink code for flagged applicants."""
from alembic import op
import sqlalchemy as sa

revision = "5d1f0c2b7a93"
down_revision = "29a325ec4b15"
branch_labels = depends_on = None


def upgrade():
    # Postgres names the constraint verification_attempts_code_key, as db.create_all() does.
    op.add_column("verification_attempts", sa.Column("code", sa.String, unique=True))


def downgrade():
    # Dropping the column drops its unique constraint too.
    op.drop_column("verification_attempts", "code")
