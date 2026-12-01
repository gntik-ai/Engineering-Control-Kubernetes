"""Keep how Argo CD is read, and the environments of a project it deploys."""

import sqlalchemy as sa
from alembic import op

revision = "0113"
down_revision = "0112"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh installations may already have the current ORM schema.
    tables = sa.inspect(op.get_bind()).get_table_names()
    if "argo_connections" not in tables:
        op.create_table(
            "argo_connections",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column("server", sa.String(300), nullable=False),
            sa.Column("username", sa.String(120), nullable=False),
            sa.Column("sealed_password", sa.Text(), nullable=False),
            sa.Column("state", sa.String(12), nullable=False),
            sa.Column("detail", sa.Text(), nullable=True),
            sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
    if "project_environments" not in tables:
        op.create_table(
            "project_environments",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "project_id",
                sa.Uuid(),
                sa.ForeignKey("projects.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("name", sa.String(40), nullable=False),
            sa.Column("application", sa.String(120), nullable=False),
            sa.Column("state", sa.String(12), nullable=False),
            sa.Column("detail", sa.Text(), nullable=True),
            sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("installed", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("project_id", "name", name="uq_project_environments_name"),
        )
        op.create_index(
            "ix_project_environments_project_id", "project_environments", ["project_id"]
        )


def downgrade():
    op.drop_table("project_environments")
    op.drop_table("argo_connections")
