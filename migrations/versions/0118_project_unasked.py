"""Let a project say what the platform may do with a change without asking: publish
what the reader passed, and merge what GitHub's checks passed."""

import sqlalchemy as sa
from alembic import op

revision = "0118"
down_revision = "0117"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh installations may already have the current ORM schema.
    inspector = sa.inspect(op.get_bind())
    if "unasked" not in {c["name"] for c in inspector.get_columns("projects")}:
        op.add_column("projects", sa.Column("unasked", sa.JSON(), nullable=True))


def downgrade():
    with op.batch_alter_table("projects") as batch:
        batch.drop_column("unasked")
