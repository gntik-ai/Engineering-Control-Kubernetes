"""Keep where a project's services were read from, and what said each is installed."""

import sqlalchemy as sa
from alembic import op

revision = "0106"
down_revision = "0105"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh installations may already have the current ORM schema.
    bind = op.get_bind()
    have = {c["name"] for c in sa.inspect(bind).get_columns("project_services")}
    if "found" not in have:
        op.add_column("project_services", sa.Column("found", sa.JSON(), nullable=True))
    if "project_deployments" not in sa.inspect(bind).get_table_names():
        op.create_table(
            "project_deployments",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "project_id",
                sa.Uuid(),
                sa.ForeignKey("projects.id", ondelete="CASCADE"),
                nullable=False,
                unique=True,
            ),
            sa.Column("repository", sa.String(200), nullable=True),
            sa.Column("state", sa.String(12), nullable=False),
            sa.Column("detail", sa.Text(), nullable=True),
            sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("sources", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )


def downgrade():
    op.drop_table("project_deployments")
    with op.batch_alter_table("project_services") as batch:
        batch.drop_column("found")
