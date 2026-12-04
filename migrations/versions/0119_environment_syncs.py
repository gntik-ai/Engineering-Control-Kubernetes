"""Let a project say that the platform may ask Argo CD to synchronize its staging."""

import sqlalchemy as sa
from alembic import op

revision = "0119"
down_revision = "0118"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh installations may already have the current ORM schema.
    inspector = sa.inspect(op.get_bind())
    if "syncs" not in {c["name"] for c in inspector.get_columns("project_environments")}:
        op.add_column(
            "project_environments",
            sa.Column("syncs", sa.Boolean(), nullable=False, server_default=sa.false()),
        )


def downgrade():
    with op.batch_alter_table("project_environments") as batch:
        batch.drop_column("syncs")
