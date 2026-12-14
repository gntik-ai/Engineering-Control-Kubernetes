"""Keep the namespace of the cluster a project's sandboxes work in."""

import sqlalchemy as sa
from alembic import op

revision = "0125"
down_revision = "0124"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh installations may already have the current ORM schema.
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("projects")}
    if "cluster_namespace" not in columns:
        op.add_column("projects", sa.Column("cluster_namespace", sa.String(63), nullable=True))


def downgrade():
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("projects")}
    if "cluster_namespace" in columns:
        with op.batch_alter_table("projects") as batch:
            batch.drop_column("cluster_namespace")
