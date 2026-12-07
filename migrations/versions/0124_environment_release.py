"""Keep how a merge reaches a project's staging: the workflow that builds what was
merged, the file that names the version staging installs, and who writes it there."""

import sqlalchemy as sa
from alembic import op

revision = "0124"
down_revision = "0123"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh installations may already have the current ORM schema.
    columns = {
        column["name"] for column in sa.inspect(op.get_bind()).get_columns("project_environments")
    }
    if "release" not in columns:
        op.add_column("project_environments", sa.Column("release", sa.JSON(), nullable=True))


def downgrade():
    columns = {
        column["name"] for column in sa.inspect(op.get_bind()).get_columns("project_environments")
    }
    if "release" in columns:
        with op.batch_alter_table("project_environments") as batch:
            batch.drop_column("release")
